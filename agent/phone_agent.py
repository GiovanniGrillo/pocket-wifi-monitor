#!/usr/bin/env python3
"""Autonomous mobile-signal sensor that runs ON an Android phone (Termux).

Leave the phone (with the SIM) at the mountain spot. Each cycle this reads the
serving-cell signal via Termux:API, runs a tiny data-works check, and POSTs the
sample to collector.py on your home PC (over Tailscale), so you watch the
mountain connection live from home. It also keeps a local CSV/JSONL backup in
case the uplink drops.

Why a phone: its modem is far better than the cheap pocket-wifi — it supports
all the bands (incl. B20 800 MHz), reads RSRP/RSRQ/SINR accurately, has a
battery, and has no broken SIM tray.

Setup on the phone (no root):
  1. Install Termux and Termux:API (from F-Droid).
  2. In Termux:  pkg install python termux-api
  3. Copy this folder over (at least phone_agent.py + bands.py).
  4. Install Tailscale on phone and PC; get the PC's Tailscale IP (100.x.y.z).
  5. Run:
       python phone_agent.py --collector http://100.x.y.z:8099 --token SECRET --interval 30

Runs until Ctrl-C. Stdlib + Termux:API only — no pip packages needed.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from bands import band_label, classify_signal, decode_earfcn

LAT_URL = "http://connectivitycheck.gstatic.com/generate_204"
BASE = Path(__file__).parent
DATA_DIR = BASE / "data"


def _run_json(cmd: list[str], timeout: int = 10):
    """Run a termux-api command and parse its JSON, or return None."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    out = (p.stdout or "").strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None


def _first(d: dict, *keys):
    """First present, non-empty value among keys (cellinfo field names vary)."""
    for k in keys:
        if k in d and d[k] not in (None, "", 2147483647):  # 2147483647 = 'unavailable'
            return d[k]
    return None


def bars_from_rsrp(rsrp):
    if rsrp is None:
        return ""
    for thr, b in ((-85, 5), (-95, 4), (-105, 3), (-115, 2)):
        if rsrp >= thr:
            return b
    return 1


def read_signal() -> dict:
    """Parse the registered LTE cell from termux-telephony-cellinfo, plus
    operator/network type from termux-telephony-deviceinfo. Best-effort:
    returns {} silently if Termux:API or the fields are unavailable."""
    s: dict = {}
    dev = _run_json(["termux-telephony-deviceinfo"]) or {}
    if isinstance(dev, dict):
        op = dev.get("network_operator_name") or dev.get("sim_operator_name")
        if op:
            s["operator"] = op
        nt = dev.get("data_network_type") or dev.get("network_type")
        if nt:
            s["network_type"] = str(nt).upper()

    cells = _run_json(["termux-telephony-cellinfo"])
    cell = None
    if isinstance(cells, list):
        lte = [c for c in cells if isinstance(c, dict) and str(c.get("type", "")).lower() == "lte"]
        cell = next((c for c in lte if c.get("registered")), None) or (lte[0] if lte else None)
    if not isinstance(cell, dict):
        return s

    rsrp = _num(_first(cell, "rsrp", "dbm"))
    rsrq = _num(_first(cell, "rsrq"))
    sinr = _num(_first(cell, "rssnr", "sinr", "rssi_snr"))  # absent on some skins (e.g. MIUI)
    earfcn = _num(_first(cell, "earfcn", "arfcn"))
    ci = _num(_first(cell, "ci", "cid", "cell_identity"))
    pci = _num(_first(cell, "pci", "physical_cell_id"))
    tac = _num(_first(cell, "tac"))
    mcc = _first(cell, "mcc")
    mnc = _first(cell, "mnc")

    s["sig_rsrp"] = "" if rsrp is None else rsrp
    s["sig_rsrq"] = "" if rsrq is None else rsrq
    s["sig_sinr"] = "" if sinr is None else sinr
    s["sig_quality"] = classify_signal(rsrp, sinr)
    s["signal_bars"] = bars_from_rsrp(rsrp)
    # Band: prefer the direct "bands" list (Termux gives e.g. [3]); fall back to
    # decoding an EARFCN on phones that report that instead.
    band_list = cell.get("bands") if isinstance(cell.get("bands"), list) else None
    if band_list:
        bn = _num(band_list[0])
        label, low = band_label(bn)
        s["sig_band"] = label
        s["sig_earfcn"] = ""
    else:
        earfcn2, _, label, low = decode_earfcn(earfcn)
        s["sig_band"] = label
        s["sig_earfcn"] = "" if earfcn2 is None else earfcn2
    s["sig_band_low"] = "" if low is None else ("1" if low else "0")
    if ci is not None:
        s["sig_cell_id"] = ci
        if ci > 255:
            s["sig_enbid"] = ci >> 8  # ECI = eNB<<8 | sector
    if pci is not None:
        s["sig_pci"] = pci
    if tac is not None:
        s["sig_tac_lac"] = tac
    if mcc and mnc:
        s["operator_numeric"] = f"{mcc}{int(mnc):02d}" if str(mnc).isdigit() else f"{mcc}{mnc}"
    return s


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Report a redirect instead of following it: captive portals answer with one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_PROBE = urllib.request.build_opener(_NoRedirect)


def http_check(timeout_s: int = 8) -> dict:
    r: dict = {}
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(LAT_URL, method="GET")
        with _PROBE.open(req, timeout=timeout_s) as resp:
            r["http_code"] = resp.status
            r["http_ms"] = round((time.monotonic() - t0) * 1000, 1)
            # Only the empty 204 proves real Internet access, as in Android's own
            # check: a 200 or a 3xx usually comes from a captive portal.
            r["http_ok"] = resp.status == 204
    except urllib.error.HTTPError as e:  # redirects (not followed), 4xx and 5xx
        r["http_code"] = e.code
        r["http_ms"] = round((time.monotonic() - t0) * 1000, 1)
        r["http_ok"] = False
        r["http_error"] = f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - any other failure means link down
        r["http_ok"] = False
        r["http_error"] = str(e)[:120]
    return r


# Durable outbox: every sample is appended here first (this is also the full
# local backup of the whole run). A byte cursor remembers how far the collector
# has acked, so after any gap — PC off for a day, phone reboot — the next flush
# re-sends exactly what was missed, in batches, and nothing is lost.
OUTBOX = DATA_DIR / "outbox.jsonl"
CURSOR = DATA_DIR / "outbox.cursor"
BATCH = 400
# Once everything is acked and the outbox passes ROTATE_BYTES, it is gzipped
# into ARCHIVE_DIR (about 10x smaller) and started afresh; archives older than
# ARCHIVE_KEEP_DAYS are deleted. The PC already holds every acked sample.
ROTATE_BYTES = 4 * 1024 * 1024
ARCHIVE_DIR = DATA_DIR / "archive"
ARCHIVE_KEEP_DAYS = 90


DOWN_URL = "https://speed.cloudflare.com/__down?bytes={n}"


def _lat_once(timeout_s: int = 8):
    """Round-trip time (ms) of a tiny HTTP request, or None."""
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(LAT_URL, timeout=timeout_s) as r:
            r.read(16)
        return round((time.monotonic() - t0) * 1000, 1)
    except Exception:  # noqa: BLE001
        return None


def _dl_bytes(url: str, deadline: float) -> int:
    """Download from url until EOF or the deadline; return bytes received."""
    got = 0
    try:
        # A UA header is required: Cloudflare's speed endpoint 403s the default.
        req = urllib.request.Request(url, headers={"User-Agent": "pocket-wifi-monitor/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            while time.monotonic() < deadline:
                chunk = r.read(65536)
                if not chunk:
                    break
                got += len(chunk)
    except Exception:  # noqa: BLE001
        pass
    return got


def run_stress(secs: int, streams: int, budget_mb: int) -> dict:
    """Measure the phone's own mobile link: aggregate download throughput over
    `streams` parallel flows for ~`secs`, plus latency idle vs under load
    (bufferbloat). Hard-capped at `budget_mb` of data."""
    chunk = 2 * 1024 * 1024   # smaller chunk => the budget cap overshoots less
    budget = budget_mb * 1024 * 1024
    total = [0]
    reserved = [0]            # bytes already promised to in-flight requests
    lock = threading.Lock()

    idle = [m for m in (_lat_once() for _ in range(3)) if m is not None]
    lat_idle = round(statistics.median(idle), 1) if idle else None

    deadline = time.monotonic() + secs
    load = []

    def dlworker():
        while time.monotonic() < deadline:
            # reserve the next request's size first, so parallel streams can
            # never fetch more than the budget between them
            with lock:
                n = min(chunk, budget - reserved[0])
                if n <= 0:
                    return
                reserved[0] += n
            b = _dl_bytes(DOWN_URL.format(n=n), deadline)
            with lock:
                total[0] += b
                reserved[0] -= n - b   # give back what was not downloaded
            if b == 0:
                return

    def latworker():
        while time.monotonic() < deadline:
            m = _lat_once()
            if m is not None:
                load.append(m)
            time.sleep(1)

    start = time.monotonic()
    ts = [threading.Thread(target=dlworker, daemon=True) for _ in range(streams)]
    lt = threading.Thread(target=latworker, daemon=True)
    for t in ts:
        t.start()
    lt.start()
    for t in ts:
        t.join(secs + 30)
    elapsed = max(0.1, time.monotonic() - start)
    return {
        "dl_mbps": round(total[0] * 8 / elapsed / 1e6, 2),
        "data_mb": round(total[0] / 1024 / 1024, 1),
        "lat_idle_ms": lat_idle,
        "lat_load_ms": round(statistics.median(load), 1) if load else None,
        "streams": streams, "secs": secs,
    }


def set_wakelock(on: bool = True):
    """Hold (or release) a Termux CPU wake lock so the agent keeps running
    with the screen off. Without it Android freezes the process in doze and
    sampling/uplink stop entirely. Best-effort; needs the termux-api package."""
    try:
        subprocess.run(["termux-wake-lock" if on else "termux-wake-unlock"],
                       capture_output=True, timeout=8)
    except (subprocess.SubprocessError, FileNotFoundError):
        pass


def _have_root() -> bool:
    try:
        r = subprocess.run(["su", "-c", "id", "-u"], capture_output=True, text=True, timeout=6)
        return r.returncode == 0 and r.stdout.strip() == "0"
    except (subprocess.SubprocessError, FileNotFoundError):
        return False


def thermal_shutdown(args, temp):
    """Hard thermal limit reached. Alert the collector, release the wake-lock so
    the phone can sleep and cool, and actually power it off IF root is available.
    A non-root Android cannot power itself off from an app, so there the device's
    own hardware thermal protection stays the last line of defence."""
    rooted = _have_root()
    alert = {"timestamp": datetime.now(timezone.utc).isoformat(), "source": args.name,
             "agent_status": "thermal_shutdown",
             "stop_reason": f"batt {temp} C >= {args.shutdown_temp} C",
             "root_poweroff": rooted}
    alert.update(read_battery())
    append_outbox(alert)
    flush_outbox(args.collector, args.token)   # deliver the alarm BEFORE acting
    set_wakelock(False)                         # let the phone idle down and cool
    if rooted:
        for cmd in (["su", "-c", "svc power shutdown"], ["su", "-c", "reboot -p"]):
            try:
                subprocess.run(cmd, capture_output=True, timeout=10)
                break
            except (subprocess.SubprocessError, FileNotFoundError):
                continue
        print(f">> EMERGENZA TERMICA {temp}°C ≥ {args.shutdown_temp}: spegnimento del telefono (root).")
    else:
        print(f">> EMERGENZA TERMICA {temp}°C ≥ {args.shutdown_temp}: niente root, non posso spegnere.")
        print("   Agente fermato e wake-lock rilasciato → il telefono va in sonno e si raffredda.")
        print("   La protezione termica hardware di Android gestisce le temperature critiche.")


def read_battery() -> dict:
    """Battery % / temperature / health via Termux:API (best-effort)."""
    d = _run_json(["termux-battery-status"]) or {}
    out = {}
    if isinstance(d, dict):
        if d.get("percentage") is not None:
            out["batt_pct"] = d["percentage"]
        t = d.get("temperature")
        if isinstance(t, (int, float)):
            out["batt_temp"] = round(float(t), 1)
        if d.get("health"):
            out["batt_health"] = d["health"]
        if d.get("plugged"):
            out["batt_plugged"] = d["plugged"]
    return out


def post(collector: str, token: str, payload, timeout_s: int = 20):
    """POST a dict (one sample) or a list (batch) to /ingest.
    Returns (ok, response_dict). response_dict may carry a remote 'stop' flag."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(collector.rstrip("/") + "/ingest", data=data,
                                 method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return False, None
            try:
                return True, json.loads(resp.read() or b"{}")
            except ValueError:
                return True, {}
    except Exception:  # noqa: BLE001
        return False, None


def append_outbox(sample: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with OUTBOX.open("a") as f:
        f.write(json.dumps(sample, ensure_ascii=False) + "\n")
        f.flush()


def _read_cursor() -> int:
    try:
        return int(CURSOR.read_text().strip())
    except (OSError, ValueError):
        return 0


def rotate_outbox(now=None):
    """Archive a fully delivered outbox. Only call when the cursor is at the end.
    Crash-safe: the archive is complete before the outbox is truncated, and a
    cursor past the end of the file is already treated as "start over"."""
    now = now or time.time()
    try:
        if OUTBOX.stat().st_size < ROTATE_BYTES:
            return False
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
        dst = ARCHIVE_DIR / f"outbox_{stamp}.jsonl.gz"
        tmp = dst.with_suffix(".tmp")
        with OUTBOX.open("rb") as src, gzip.open(tmp, "wb") as out:
            shutil.copyfileobj(src, out)
        tmp.replace(dst)
        with OUTBOX.open("wb"):
            pass                      # truncate
        CURSOR.write_text("0")
    except OSError:
        return False
    for old in ARCHIVE_DIR.glob("outbox_*.jsonl.gz"):
        try:
            if now - old.stat().st_mtime > ARCHIVE_KEEP_DAYS * 86400:
                old.unlink()
        except OSError:
            pass
    return True


def flush_outbox(collector: str, token: str):
    """Send everything after the cursor, in batches, advancing the (persisted)
    byte cursor on each ack. Returns (sent, caught_up, backlog_bytes)."""
    try:
        size = OUTBOX.stat().st_size
    except OSError:
        return 0, True, 0, None
    off = _read_cursor()
    if off > size:          # file rotated/truncated -> restart from top
        off = 0
    sent = 0
    last_resp = None
    with OUTBOX.open("rb") as f:
        f.seek(off)
        while True:
            batch, consumed = [], 0
            while len(batch) < BATCH:
                line = f.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):   # partial trailing write: stop here
                    break
                consumed += len(line)
                try:
                    batch.append(json.loads(line))
                except ValueError:
                    pass  # skip a corrupt line but still advance past it
            if not batch and consumed == 0:
                break
            if batch:
                # generous timeout: a batch that times out is sent again, and on a
                # slow link that used to snowball into the same data many times over
                ok, resp = post(collector, token, batch, timeout_s=60)
                if not ok:
                    break      # leave cursor put; retry next cycle
                if isinstance(resp, dict):
                    last_resp = resp
            off += consumed
            try:
                CURSOR.write_text(str(off))
            except OSError:
                pass
            sent += len(batch)
            if consumed == 0 or f.tell() >= size:
                break
    caught_up = off >= size
    if caught_up and size >= ROTATE_BYTES:
        rotate_outbox()
    return sent, caught_up, max(0, size - off), last_resp


def _stress_params(cmd):
    """Validate a stress command from the collector with the phone's own limits:
    a malformed reply must not crash the agent, and nothing the PC sends may
    exceed these caps (mobile data costs money)."""
    if not isinstance(cmd, dict):
        return None
    try:
        return {"id": cmd.get("id"),
                "budget_mb": max(1, min(int(cmd.get("budget_mb", 50)), 1000)),
                "streams": max(1, min(int(cmd.get("streams", 3)), 16)),
                "secs": max(5, min(int(cmd.get("secs", 15)), 120))}
    except (TypeError, ValueError, OverflowError):
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collector", required=True,
                    help="base URL of collector.py, e.g. http://100.x.y.z:8099")
    ap.add_argument("--token", default=os.environ.get("POCKET_WIFI_TOKEN", ""),
                    help="shared secret (must match collector); default: $POCKET_WIFI_TOKEN")
    ap.add_argument("--interval", type=int, default=30, help="seconds between samples")
    ap.add_argument("--name", default=socket.gethostname() or "phone",
                    help="label for this sensor shown on the dashboard")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--max-temp", type=float, default=44.0,
                    help="°C batteria: soglia di AVVISO (continua a monitorare) (default 44)")
    ap.add_argument("--shutdown-temp", type=float, default=46.0,
                    help="°C batteria: soglia di EMERGENZA → spegnimento se root, altrimenti stop+sonno (default 46)")
    ap.add_argument("--temp-strikes", type=int, default=3,
                    help="letture consecutive sopra la soglia di emergenza prima di agire (default 3)")
    args = ap.parse_args()

    print(f"phone_agent -> {args.collector} | ogni {args.interval}s | name={args.name}")
    if not read_signal():
        print("ATTENZIONE: nessun dato segnale da Termux:API. Controlla di aver installato")
        print("  'termux-api' (pkg install termux-api) e l'app Termux:API, e dato i permessi")
        print("  Telefono/Posizione. Si continua comunque loggando solo la connettivita'.")

    print(f"outbox: {OUTBOX}  (backlog non consegnato: {max(0, OUTBOX.stat().st_size - _read_cursor()) if OUTBOX.exists() else 0} byte)")
    print(f"sicurezza: AVVISO a ≥ {args.max_temp}°C, EMERGENZA (spegni/stop) a ≥ {args.shutdown_temp}°C "
          f"per {args.temp_strikes} letture; stop remoto via collector.")

    # Keep the CPU awake so the agent keeps sampling/sending with the screen off.
    set_wakelock(True)
    print("wake-lock acquisito (gira a schermo spento).")

    over_hot = 0
    last_stress_id = None
    agent_started = time.monotonic()   # for "how long the agent has been running"
    while True:
        sample = {"timestamp": datetime.now(timezone.utc).isoformat(), "source": args.name,
                  "sim_status": "ready"}
        sample.update(read_signal())
        sample.update(http_check())
        sample.update(read_battery())
        sample["connection_status"] = "connected" if sample.get("http_ok") else "disconnected"
        sample["agent_uptime_s"] = round(time.monotonic() - agent_started)

        temp = sample.get("batt_temp")
        hot = isinstance(temp, (int, float)) and temp >= args.max_temp
        if hot:
            sample["batt_warn"] = 1          # flagged on the dashboard too
        over_hot = over_hot + 1 if (isinstance(temp, (int, float)) and temp >= args.shutdown_temp) else 0
        append_outbox(sample)

        # Deliver this sample plus anything missed since last time (PC off,
        # reboot, ...): the file + byte cursor make it survive restarts.
        sent, caught_up, backlog, resp = flush_outbox(args.collector, args.token)
        stop_remote = bool(isinstance(resp, dict) and resp.get("stop") is True)
        stress_cmd = _stress_params(resp.get("stress")) if isinstance(resp, dict) else None

        q = sample.get("sig_quality") or "?"
        band = sample.get("sig_band") or "?"
        rsrp = sample.get("sig_rsrp", "?")
        http = sample.get("http_code") or ("FAIL" if not sample.get("http_ok") else "?")
        uplink = ("ok" + (f" (recuperati {sent})" if sent > 1 else "")) if caught_up \
            else f"NO (arretrato {backlog // 1024} KB)"
        tstr = (f" | {temp}°C" + ("🔥" if hot else "")) if isinstance(temp, (int, float)) else ""
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {band} RSRP {rsrp} ({q}) "
              f"| http {http} | uplink {uplink}{tstr}")

        # EMERGENCY thermal limit takes priority over everything.
        if over_hot >= args.temp_strikes:
            thermal_shutdown(args, temp)
            return 0

        if stop_remote:
            final = {"timestamp": datetime.now(timezone.utc).isoformat(), "source": args.name,
                     "agent_status": "stopped", "stop_reason": "stop remoto"}
            final.update(read_battery())
            append_outbox(final)
            flush_outbox(args.collector, args.token)   # prova a consegnare l'avviso
            set_wakelock(False)
            print(">> STOP remoto. Agente terminato.")
            return 0

        # Remote-requested stress test (one-shot): run it on the phone's own
        # mobile link, then report the result back through the outbox.
        if isinstance(stress_cmd, dict) and stress_cmd.get("id") != last_stress_id:
            last_stress_id = stress_cmd.get("id")
            print(f">> STRESS TEST: {stress_cmd['streams']} flussi, {stress_cmd['secs']}s, "
                  f"max {stress_cmd['budget_mb']} MB ...")
            res = run_stress(stress_cmd["secs"], stress_cmd["streams"], stress_cmd["budget_mb"])
            result = {"timestamp": datetime.now(timezone.utc).isoformat(), "source": args.name,
                      "kind": "stress_result", "stress_id": stress_cmd.get("id")}
            result.update(res)
            for k in ("sig_band", "sig_rsrp", "sig_quality"):
                if sample.get(k) not in (None, ""):
                    result[k] = sample[k]
            append_outbox(result)
            flush_outbox(args.collector, args.token)
            print(f">> risultato: {res['dl_mbps']} Mbps | latenza {res['lat_idle_ms']}→"
                  f"{res['lat_load_ms']} ms | dati {res['data_mb']} MB")

        if args.once:
            return 0
        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    sys.exit(main())
