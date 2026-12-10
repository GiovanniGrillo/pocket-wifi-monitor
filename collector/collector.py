#!/usr/bin/env python3
"""Home-PC receiver for the remote phone sensor.

Runs on your computer at home. The phone (agent/phone_agent.py) POSTs its
samples here over Tailscale; they are stored in data/remote_YYYYMMDD.jsonl and
shown by three web pages.

    python3 collector.py          # then open http://127.0.0.1:8099

The first run creates a random token and keeps it in data/config.json. To add
a phone, press "Add phone" in the dashboard: it shows a QR code and a one-line
command that installs and configures the agent on the phone (Termux), so the
token never has to be typed.

Reachability: the phone is behind mobile CGNAT and this PC behind a home
router, so neither is directly reachable. Tailscale on both traverses NAT with
no port forwarding.
"""
import argparse
import bisect
import glob
import gzip
import hmac
import ipaddress
import json
import math
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import qr

BASE = Path(__file__).parent
DATA_DIR = BASE / "data"
HTML = BASE / "dashboard.html"
STATS_HTML = BASE / "stats.html"
EXPLORE_HTML = BASE / "explore.html"
FONTS_DIR = BASE / "fonts"
_FONT_TYPES = {".woff2": "font/woff2", ".css": "text/css; charset=utf-8"}

QUALITY_ORDER = ["very_poor", "poor", "fair", "good", "excellent"]

_lock = threading.Lock()
_latest = {"ts": None, "fields": {}, "source": ""}

# Push notifications (optional): POST the message body to NOTIFY_URL, e.g. an
# ntfy.sh topic (https://ntfy.sh/your-topic). Fired on sensor offline, overheat/
# stop and SIM loss. Keeps the 30-day unattended run from failing silently.
NOTIFY_URL = ""
OFFLINE_MIN = 60
_notify_state = {"offline": False, "sim_ready": True}


def _notify(title: str, msg: str):
    if not NOTIFY_URL:
        return
    def _send():
        try:
            req = urllib.request.Request(
                NOTIFY_URL, data=msg.encode("utf-8"), method="POST",
                headers={"Title": title, "Priority": "high", "Tags": "warning"})
            urllib.request.urlopen(req, timeout=10)
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=_send, daemon=True).start()


def _check_alerts(items):
    """Fire notifications from freshly ingested samples (best-effort)."""
    if not NOTIFY_URL:
        return
    for it in items:
        src = it.get("source", "phone")
        st = it.get("agent_status")
        if st == "thermal_shutdown":
            _notify("🌡️ Sensore: SURRISCALDAMENTO",
                    f"{src}: batteria {it.get('batt_temp','?')}°C — agente fermato e messo a raffreddare.")
        elif st == "stopped":
            _notify("⏹️ Sensore fermato", f"{src}: stop remoto.")
        sim = it.get("sim_status")
        if sim is not None:
            ready = sim in ("ready", "valid")
            if _notify_state["sim_ready"] and not ready:
                _notify("📵 SIM persa", f"{src}: sim_status={sim}")
            _notify_state["sim_ready"] = ready
    if _notify_state["offline"]:
        _notify("✅ Sensore di nuovo online", "I dati stanno di nuovo arrivando.")
        _notify_state["offline"] = False


def _offline_monitor():
    """Background: warn once when no sample has arrived for OFFLINE_MIN minutes."""
    while True:
        time.sleep(60)
        with _lock:
            ts = _latest["ts"]
        if ts is None:
            continue
        age = (datetime.now(timezone.utc) - ts).total_seconds()
        if age > OFFLINE_MIN * 60 and not _notify_state["offline"]:
            _notify("⚠️ Sensore OFFLINE", f"Nessun dato da ~{int(age/60)} minuti.")
            _notify_state["offline"] = True


def _auto_stress_scheduler(hours, budget_mb):
    """Background: at the top of each configured LOCAL hour, queue one stress
    test (the phone runs it at its next poll). Once per hour per day."""
    done = set()
    while True:
        now = datetime.now()
        key = (now.date().isoformat(), now.hour)
        if now.hour in hours and key not in done:
            with _lock:
                if not _control.get("stress"):
                    _control["stress"] = {"id": int(datetime.now(timezone.utc).timestamp()),
                                          "budget_mb": budget_mb, "streams": 3, "secs": 15}
                    _save_control()
            done.add(key)
            if len(done) > 100:
                done = set(sorted(done)[-50:])
        time.sleep(60)


CONTROL_FILE = DATA_DIR / "control.json"
# Remote control the phone reads on each POST: a kill-switch and an optional
# one-shot stress-test command. `stress` is null, or {id, budget_mb, streams, secs}.
_control = {"stop": False, "stress": None}
_last_stress = {}  # most recent stress-test result reported by the phone


def _load_control():
    try:
        _control.update(json.loads(CONTROL_FILE.read_text()))
    except (OSError, ValueError):
        pass


def _save_control():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CONTROL_FILE.write_text(json.dumps(_control))
    except OSError:
        pass


_SERVER_ONLY = ("n", "t_end", "rsrp_min", "rsrp_max")   # set by compaction, never by a client
def _append_many(items: list):
    """Persist a batch of samples with one open of today's file. (The Data page
    exports CSV whenever a spreadsheet is wanted.)"""
    if not items:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    with (DATA_DIR / f"remote_{day}.jsonl").open("a") as f:
        f.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items))


def _parse_ts(s):
    try:
        dt = datetime.fromisoformat(str(s))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# In-memory store. Every stored sample is read from disk ONCE at startup and
# then kept here, de-duplicated by (source, timestamp): /history and /recent no
# longer re-parse hundreds of MB on every call, and the phone's catch-up
# re-sends are dropped at the door instead of being written again.
# ---------------------------------------------------------------------------
_store_lock = threading.RLock()
_samples = []          # [(datetime, dict)], oldest first
_seen = set()          # (source, timestamp) of every stored record
_store = {"loaded": False, "version": 0}
_hist_cache = {}       # days -> (version, computed_at, result)


def _key(d):
    return (d.get("source"), d.get("timestamp"))


def _read_file(path, seen=None):
    """Parse one jsonl file. With `seen`, lines whose (source, timestamp) is
    already in it are skipped before the (comparatively slow) clean-up."""
    out = []
    local = set()          # duplicates inside this same file (resends land in one day)
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                if seen is not None:
                    src, ts = d.get("source"), d.get("timestamp")
                    if type(ts) is str and (src is None or type(src) is str):
                        if (src, ts) in seen or (src, ts) in local:
                            continue
                        local.add((src, ts))
                d = _clean(d)
                dt = _parse_ts(d.get("timestamp"))
                if dt is not None:
                    out.append((dt, d))
    except OSError:
        pass
    return out


def _ensure_loaded(force=False):
    """Load every remote_*.jsonl into memory (once), de-duplicated."""
    with _store_lock:
        if _store["loaded"] and not force:
            return
        _samples.clear()
        _seen.clear()
        for path in sorted(glob.glob(str(DATA_DIR / "remote_*.jsonl"))):
            for dt, d in _read_file(path, _seen):
                k = _key(d)
                if k in _seen:
                    continue
                _seen.add(k)
                _samples.append((dt, d))
        _samples.sort(key=lambda x: x[0])
        _store["loaded"] = True
        _store["version"] += 1
        _hist_cache.clear()


def _store_add(items: list, persist=None) -> list:
    """Add freshly received samples and return only the new ones. `persist`
    is called with them first: if it raises, nothing is added (so the phone's
    retry is not mistaken for a duplicate)."""
    with _store_lock:
        _ensure_loaded()
        fresh, keys = [], set()
        for d in items:
            k = _key(d)
            if k in _seen or k in keys:
                continue
            dt = _parse_ts(d.get("timestamp"))
            if dt is None or _covered(d.get("source"), dt):
                continue
            keys.add(k)
            fresh.append(d)
        if persist is not None:
            persist(fresh)
        for d in fresh:
            dt = _parse_ts(d.get("timestamp"))
            _seen.add(_key(d))
            if _samples and dt < _samples[-1][0]:
                bisect.insort(_samples, (dt, d), key=lambda x: x[0])
            else:
                _samples.append((dt, d))
        if fresh:
            _store["version"] += 1
        return fresh


def _covered(source, dt) -> bool:
    """True if `dt` falls inside an already compacted run of the same source.
    After a restart only a run's first timestamp is known, so without this a
    full outbox re-send from the phone would count those samples twice."""
    i = bisect.bisect_right(_samples, dt, key=lambda x: x[0])
    floor = dt - timedelta(hours=1, minutes=5)      # runs never span more than an hour
    for j in range(i - 1, -1, -1):
        start, rec = _samples[j]
        if start < floor:
            break
        if "t_end" in rec and rec.get("source") == source:
            end = _parse_ts(rec["t_end"])
            if end is not None and start <= dt <= end:
                return True
    return False


def _load_samples(days: int):
    """All stored samples within the last `days`, oldest first (a snapshot)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with _store_lock:
        _ensure_loaded()
        i = bisect.bisect_left(_samples, cutoff, key=lambda x: x[0])
        return _samples[i:]


def _w(d) -> int:
    """How many raw samples a stored record stands for (compacted runs > 1)."""
    try:
        return max(1, int(d.get("n", 1)))
    except (TypeError, ValueError):
        return 1


def _wmedian(pairs):
    """Weighted median of [(value, weight)]; None when empty."""
    pairs = sorted((v, w) for v, w in pairs if v is not None)
    tot = sum(w for _, w in pairs)
    if not tot:
        return None
    half, acc = tot / 2, 0
    for i, (v, w) in enumerate(pairs):
        acc += w
        if acc > half:
            return v
        if acc == half:   # even split: mean of the two middle values
            return (v + pairs[i + 1][0]) / 2
    return pairs[-1][0]


# ---------------------------------------------------------------------------
# Compaction: consecutive samples that say the same thing (same cell, band,
# quality and connectivity, RSRP/RSRQ within a couple of dB) are folded into a
# single record carrying `n` (how many samples), `t_end` and min/max. A run
# never crosses a local-hour boundary, so the per-hour and per-day stats stay
# exact; only very recent data (the live table) is kept raw.
# ---------------------------------------------------------------------------
COMPACT_KEEP_RAW_H = 6      # the last hours stay sample-by-sample
COMPACT_TOL_DB = 2          # RSRP/RSRQ wiggle still counted as "the same"
COMPACT_MAX_GAP_S = 300     # a hole longer than this ends a run
_SAME_FIELDS = ("source", "operator", "network_type", "sig_band", "sig_cell_id",
                "sig_pci", "sig_quality", "http_ok", "connection_status")


def _num_or_none(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _same_run(ref, ref_dt, prev_end, d, dt):
    if not _is_signal_sample(d) or not _is_signal_sample(ref):
        return False
    if any(ref.get(k) != d.get(k) for k in _SAME_FIELDS):
        return False
    if (dt - prev_end).total_seconds() > COMPACT_MAX_GAP_S:
        return False
    a, b = ref_dt.astimezone(), dt.astimezone()
    if (a.date(), a.hour, a.utcoffset()) != (b.date(), b.hour, b.utcoffset()):  # DST repeats an hour
        return False
    for k in ("sig_rsrp", "sig_rsrq"):
        x, y = _num_or_none(ref.get(k)), _num_or_none(d.get(k))
        if (x is None) != (y is None):
            return False
        if x is not None and abs(x - y) > COMPACT_TOL_DB:
            return False
    return True


def _merge_run(run):
    """Fold [(dt, d)] into one record (a single sample is returned untouched)."""
    if len(run) == 1:
        return run[0]
    first, last = run[0][1], run[-1][1]
    m = dict(first)
    m["n"] = sum(_w(d) for _, d in run)
    m["t_end"] = last.get("t_end") or last.get("timestamp")
    for k in ("sig_rsrp", "sig_rsrq", "sig_sinr", "http_ms"):
        med = _wmedian([(_num_or_none(d.get(k)), _w(d)) for _, d in run])
        if med is not None:
            m[k] = round(med, 1) if k == "http_ms" else int(round(med))
    rs = [(_num_or_none(d.get("rsrp_min", d.get("sig_rsrp"))), _num_or_none(d.get("rsrp_max", d.get("sig_rsrp"))))
          for _, d in run]
    lows = [a for a, _ in rs if a is not None]
    highs = [b for _, b in rs if b is not None]
    if lows:
        m["rsrp_min"], m["rsrp_max"] = min(lows), max(highs)
    for k in ("batt_pct", "batt_temp", "batt_health", "batt_plugged", "agent_uptime_s", "http_code"):
        if k in last:
            m[k] = last[k]
    if any(d.get("batt_warn") for _, d in run):
        m["batt_warn"] = 1
    return run[0][0], m


def _compact_list(samples):
    out, run, end = [], [], None
    for dt, d in samples:
        if run and _same_run(run[0][1], run[0][0], end, d, dt):
            run.append((dt, d))
        else:
            if run:
                out.append(_merge_run(run))
            run = [(dt, d)]
        end = _parse_ts(d.get("t_end")) or dt
    if run:
        out.append(_merge_run(run))
    return out


def _rewrite_files(backup_dir=None):
    """Write the in-memory store back as one jsonl per sample day (UTC) and
    drop the old files: moved to `backup_dir` if given, else deleted."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    by_day = {}
    for dt, d in _samples:
        by_day.setdefault(dt.astimezone(timezone.utc).strftime("%Y%m%d"), []).append(d)
    old = set(glob.glob(str(DATA_DIR / "remote_*.jsonl")))
    if backup_dir is not None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(glob.glob(str(DATA_DIR / "remote_*.*"))):
            shutil.move(path, backup_dir / Path(path).name)
        old = set()
    written = set()
    for day, recs in by_day.items():
        path = DATA_DIR / f"remote_{day}.jsonl"
        tmp = path.with_suffix(".jsonl.tmp")
        with tmp.open("w") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
        tmp.replace(path)
        written.add(str(path))
    for path in old - written:
        try:
            Path(path).unlink()
        except OSError:
            pass


def compact(keep_raw_hours=COMPACT_KEEP_RAW_H, backup_dir=None):
    """Compact everything older than `keep_raw_hours` and rewrite the files.
    Returns (records before, records after)."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=keep_raw_hours)
    with _store_lock:
        _ensure_loaded()
        before = len(_samples)
        i = bisect.bisect_left(_samples, cutoff, key=lambda x: x[0])
        old = _compact_list(_samples[:i])
        _samples[:i] = old
        _rewrite_files(backup_dir)
        _store["version"] += 1
        _hist_cache.clear()
        return before, len(_samples)


def _compactor(every_min=30):
    while True:
        time.sleep(every_min * 60)
        try:
            b, a = compact()
            if a < b:
                print(f"[compattatore] {b} → {a} record")
        except Exception as e:  # noqa: BLE001 - never kill the server
            print(f"[compattatore] errore: {e}")


_TEXT_FIELDS = ("source", "timestamp", "operator", "network_type", "sig_band", "connection_status",
                "agent_status", "kind")
_INT_FIELDS = ("sig_rsrp", "sig_rsrq", "sig_sinr")
# Numbers the pages print: anything else in these keys is dropped, so a stored value
# can never smuggle markup into the dashboard ("" means "not measured" and stays).
_NUM_FIELDS = ("batt_pct", "batt_temp", "http_code", "http_ms", "signal_bars", "agent_uptime_s",
               "sig_cell_id", "sig_enbid", "sig_pci", "sig_tac_lac", "sig_earfcn", "sig_rssi",
               "sig_rscp", "sig_ecio", "sig_sc", "dl_mbps", "data_mb", "lat_idle_ms", "lat_load_ms",
               "stress_id", "streams", "secs", "n", "rsrp_min", "rsrp_max")
_MAX_TEXT = 120     # no legitimate field is longer than this
_MAX_KEYS = 80


_TEXT_SET, _INT_SET, _NUM_SET = frozenset(_TEXT_FIELDS), frozenset(_INT_FIELDS), frozenset(_NUM_FIELDS)


def _clean(d: dict) -> dict:
    """Make one stored/received sample safe for the aggregations and the pages:
    text fields are short strings, signal fields plain integers, numeric fields
    finite numbers, and nothing nested. A single malformed record (a buggy or
    hostile client, a hand-edited file) must never break /history or /recent,
    nor carry markup into the dashboard. One pass over the keys: this runs on
    every stored line at startup."""
    if len(d) > _MAX_KEYS:
        for k in list(d)[_MAX_KEYS:]:
            del d[k]
    for k, v in list(d.items()):
        t = type(v)
        if t is str:
            if k in _INT_SET or k in _NUM_SET:
                if v == "":
                    continue
                try:
                    f = float(v)
                    if not math.isfinite(f):
                        raise ValueError
                    d[k] = int(f) if (k in _INT_SET or f.is_integer()) else f
                except (ValueError, OverflowError):
                    del d[k]
            elif len(v) > _MAX_TEXT:
                d[k] = v[:_MAX_TEXT]
        elif t is int:
            if k in _TEXT_SET:
                d[k] = str(v)
        elif t is float:
            if not math.isfinite(v):
                del d[k]
            elif k in _TEXT_SET:
                d[k] = str(v)
            elif k in _INT_SET:
                d[k] = int(v)
        elif t is bool:
            if k in _TEXT_SET or k in _INT_SET or k in _NUM_SET:
                del d[k]
        elif v is not None:                     # lists/objects: never sent by the agent
            del d[k]
    return d


def _is_signal_sample(d: dict) -> bool:
    """Stress results and stop/thermal notices are events, not radio samples."""
    return d.get("kind") != "stress_result" and d.get("agent_status") not in ("stopped", "thermal_shutdown")


def _seed_latest():
    """After a restart, remember the last stored sample so the dashboard can
    say how long ago the phone was last heard from instead of showing '—'."""
    with _store_lock:
        _ensure_loaded()
        for dt, d in reversed(_samples):
            if d.get("kind") == "stress_result":
                continue
            _latest["ts"], _latest["fields"] = _parse_ts(d.get("t_end")) or dt, d
            _latest["source"] = str(d.get("source", "phone"))
            return


def _recent(n: int, days: int = 2, with_total: bool = False):
    """The last `n` stored records, newest first, compacted for the UI table.
    A compacted run is one row with `n` (samples) and `t_end`.

    With `with_total`, returns (rows, how many rows the window holds)."""
    sig = [d for _dt, d in _load_samples(days) if _is_signal_sample(d)]
    total = len(sig)
    rows = []
    for d in reversed(sig[-n:]):
        row = {
            "t": d.get("timestamp"),
            "operator": d.get("operator"),
            "net": d.get("network_type"),
            "band": d.get("sig_band"),
            "rsrp": d.get("sig_rsrp"),
            "rsrq": d.get("sig_rsrq"),
            "sinr": d.get("sig_sinr"),
            "http": d.get("http_code"),
            "http_ms": d.get("http_ms"),
            "http_ok": d.get("http_ok"),
            "batt": d.get("batt_pct"),
            "temp": d.get("batt_temp"),
        }
        if _w(d) > 1:
            row["n"], row["t_end"] = _w(d), d.get("t_end")
        rows.append(row)
    return (rows, total) if with_total else rows


def _conclusions(h: dict) -> list:
    """Plain-language takeaways from the aggregates (rule-based, Italian)."""
    c = []
    n = h["n"]
    if n == 0:
        return ["Ancora nessun dato: appena il telefono inizia a inviare, qui compaiono le statistiche."]
    med = h["rsrp"].get("median")
    if med is not None:
        if med >= -90:
            c.append(f"Segnale mediano RSRP {med} dBm: **buono**, presa solida.")
        elif med >= -100:
            c.append(f"Segnale mediano RSRP {med} dBm: **discreto**, utilizzabile.")
        elif med >= -110:
            c.append(f"Segnale mediano RSRP {med} dBm: **scarso**, al limite — rischioso per usi pesanti.")
        else:
            c.append(f"Segnale mediano RSRP {med} dBm: **molto scarso**, presa critica.")
    okq = h.get("pct_ok_quality")
    if okq is not None:
        c.append(f"Qualità ≥ discreta per il **{okq}%** del tempo → "
                 + ("stabile." if okq >= 80 else "ballerina, con cali frequenti." if okq < 50 else "accettabile ma con cali."))
    up = h.get("uplink_ok_pct")
    if up is not None:
        c.append(f"Dato realmente funzionante (http 204) nel **{up}%** dei campioni"
                 + (" → link affidabile." if up >= 95 else " → ci sono buchi di connettività."))
    if h.get("band_main"):
        low = h.get("low_band_pct", 0)
        c.append(f"Banda prevalente **{h['band_main']}**"
                 + (f"; banda bassa (sub-GHz, buona portata) nel {low}% del tempo." if low else
                    "; nessuna banda bassa (sub-GHz) → portata/penetrazione muri limitata."))
    if h.get("trend"):
        c.append(h["trend"])
    c.append("Per sapere quanta banda regge (es. 2 Netflix + domotica) fai un `stresstest.py` "
             "via tethering: queste statistiche misurano la presa, non la velocità sotto carico.")
    return c


def _rsrp(d):
    v = d.get("sig_rsrp")
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _history(days: int) -> dict:
    """Aggregates for the stats page, cached until new data arrives (or 20 s)."""
    now = time.monotonic()
    with _store_lock:
        ver = _store["version"]
        hit = _hist_cache.get(days)
        if hit and hit[0] == ver and now - hit[1] < 20:
            return hit[2]
    h = _compute_history(days)
    with _store_lock:
        _hist_cache[days] = (ver, now, h)
    return h


def _compute_history(days: int) -> dict:
    allrecs = _load_samples(days)
    samples = [(dt, d) for dt, d in allrecs if _is_signal_sample(d)]
    n = sum(_w(d) for _, d in samples)
    h = {"window_days": days, "n": n, "records": len(samples)}
    if not samples:
        h.update({"rsrp": {}, "quality_pct": {}, "series": [], "conclusions": _conclusions(h)})
        return h

    first = samples[0][0]
    last = max(_parse_ts(samples[-1][1].get("t_end")) or samples[-1][0], samples[-1][0])
    span_h = (last - first).total_seconds() / 3600
    h["first"], h["last"] = first.isoformat(), last.isoformat()
    h["span_hours"] = round(span_h, 1)
    h["days_covered"] = round(span_h / 24, 1)

    rw = [(_rsrp(d), _w(d)) for _, d in samples if _rsrp(d) is not None]
    if rw:
        lows = [d.get("rsrp_min", _rsrp(d)) for _, d in samples if _rsrp(d) is not None]
        highs = [d.get("rsrp_max", _rsrp(d)) for _, d in samples if _rsrp(d) is not None]
        tot = sum(w for _, w in rw)
        h["rsrp"] = {"min": min(lows), "max": max(highs),
                     "median": round(_wmedian(rw)),
                     "mean": round(sum(v * w for v, w in rw) / tot)}
    else:
        h["rsrp"] = {}

    qcount = {q: 0 for q in QUALITY_ORDER}
    for _, d in samples:
        q = d.get("sig_quality")
        if q in qcount:
            qcount[q] += _w(d)
    qtot = sum(qcount.values()) or 1
    h["quality_counts"] = qcount
    h["quality_pct"] = {q: round(100 * qcount[q] / qtot) for q in QUALITY_ORDER}
    h["pct_ok_quality"] = round(100 * (qcount["fair"] + qcount["good"] + qcount["excellent"]) / qtot)

    oks = sum(_w(d) for _, d in samples if d.get("http_ok") is True)
    h["uplink_ok_pct"] = round(100 * oks / n)
    ms = _wmedian([(float(d["http_ms"]), _w(d)) for _, d in samples
                   if isinstance(d.get("http_ms"), (int, float)) and d.get("http_ok") is True])
    h["http_ms_median"] = round(ms, 1) if ms is not None else None

    bands = {}
    low_n = 0
    net_types = {}
    for _, d in samples:
        w = _w(d)
        b = d.get("sig_band")
        if b:
            bands[b] = bands.get(b, 0) + w
        if str(d.get("sig_band_low")) == "1":
            low_n += w
        nt = d.get("network_type")
        if nt:
            net_types[nt] = net_types.get(nt, 0) + w
    h["bands"] = bands
    h["band_main"] = max(bands, key=bands.get) if bands else ""
    h["low_band_pct"] = round(100 * low_n / n)
    h["operators"] = sorted({d.get("operator") for _, d in samples if d.get("operator")})
    h["net_types"] = net_types
    h["seen_5g"] = any("NR" in k.upper() or "5G" in k.upper() for k in net_types)

    # One pass for the time series (hour/day buckets), hour-of-day and day-by-day
    # views, all in LOCAL time. Compacted runs never cross an hour, so each
    # record falls entirely in one bucket.
    bucket = "hour" if span_h <= 72 else "day"
    buckets, by_hour, bd = {}, {}, {}
    for dt, d in samples:
        w, r = _w(d), _rsrp(d)
        loc = dt.astimezone()
        q_ok = d.get("sig_quality") in ("fair", "good", "excellent")
        up = d.get("http_ok") is True
        key = loc.replace(minute=0, second=0, microsecond=0) if bucket == "hour" \
            else loc.replace(hour=0, minute=0, second=0, microsecond=0)
        for e in (buckets.setdefault(key, {"rsrp": [], "okq": 0, "up": 0, "n": 0}),
                  by_hour.setdefault(loc.hour, {"rsrp": [], "okq": 0, "up": 0, "n": 0}),
                  bd.setdefault(loc.date().isoformat(), {"rsrp": [], "okq": 0, "up": 0, "n": 0, "hours": {}})):
            e["n"] += w
            if r is not None:
                e["rsrp"].append((r, w))
            e["okq"] += w if q_ok else 0
            e["up"] += w if up else 0
        he = bd[loc.date().isoformat()]["hours"].setdefault(loc.hour, {"okq": 0, "n": 0})
        he["n"] += w
        he["okq"] += w if q_ok else 0

    def med(e):
        m = _wmedian(e["rsrp"])
        return round(m) if m is not None else None

    def pct(x, e):
        return round(100 * x / e["n"]) if e["n"] else None

    h["bucket"] = bucket
    h["series"] = [{"t": k.isoformat(), "n": e["n"], "rsrp_median": med(e), "ok_rate": pct(e["up"], e)}
                   for k, e in sorted(buckets.items())]

    # Simple trend: median RSRP of first third vs last third of the window (by samples).
    if n >= 12 and rw:
        third = sum(w for _, w in rw) / 3
        early, late, acc = [], [], 0
        for v, w in rw:
            if acc < third:
                early.append((v, w))
            acc += w
        acc = 0
        for v, w in reversed(rw):
            if acc < third:
                late.append((v, w))
            acc += w
        diff = round(_wmedian(late) - _wmedian(early))
        # Structured trend so the UI can localise it; the Italian sentence
        # below stays only for the server-side _conclusions list.
        h["trend_db"] = abs(diff)
        if abs(diff) >= 3:
            h["trend_dir"] = "up" if diff > 0 else "down"
            h["trend"] = (f"Andamento: il segnale è {'migliorato' if diff > 0 else 'peggiorato'} "
                          f"di ~{abs(diff)} dB dall'inizio del periodo.")
        else:
            h["trend_dir"] = "flat"
            h["trend"] = "Andamento: segnale sostanzialmente stabile nel periodo."

    # Breakdown by hour-of-day — reveals peak-hour congestion.
    empty = {"rsrp": [], "okq": 0, "up": 0, "n": 0}
    h["by_hour"] = [{"hour": hh, "n": e["n"], "rsrp_median": med(e),
                     "ok_quality_pct": pct(e["okq"], e), "uplink_ok_pct": pct(e["up"], e)}
                    for hh, e in ((hh, by_hour.get(hh, empty)) for hh in range(24))]

    # Per-day aggregates, each with its own 24h quality profile.
    h["by_day"] = [{
        "date": day, "n": e["n"], "rsrp_median": med(e),
        "ok_quality_pct": pct(e["okq"], e), "uplink_ok_pct": pct(e["up"], e),
        "hours": [round(100 * e["hours"][hh]["okq"] / e["hours"][hh]["n"])
                  if hh in e["hours"] and e["hours"][hh]["n"] else None for hh in range(24)],
    } for day, e in sorted(bd.items())]

    # Rough data-usage estimate for the window: stress tests (the big, known
    # cost) + a small per-sample overhead for the continuous monitoring.
    stress_mb = sum(float(d["data_mb"]) for _, d in allrecs
                    if d.get("kind") == "stress_result" and isinstance(d.get("data_mb"), (int, float)))
    agent_mb = n * 0.003   # ~3 KB per cycle (POST + 204 check), estimate
    h["data_stress_mb"] = round(stress_mb, 1)
    h["data_used_mb"] = round(stress_mb + agent_mb, 1)

    h["conclusions"] = _conclusions(h)
    h["last_stress"] = dict(_last_stress)
    return h


AGENT_DIR = BASE.parent / "agent"
AGENT_FILES = ("phone_agent.py", "bands.py", "start.sh")   # what /agent/ may serve
PAIR_HTML = BASE / "pair.html"
PAIR_TTL_S = 30 * 60


def _resolve_token(cli: str) -> str:
    """--token, else $POCKET_WIFI_TOKEN, else the one saved in data/config.json,
    else a new random one saved there (readable only by this user)."""
    tok = cli or os.environ.get("POCKET_WIFI_TOKEN", "")
    if tok:
        return tok
    try:
        tok = json.loads((DATA_DIR / "config.json").read_text()).get("token", "")
    except (OSError, ValueError, AttributeError):
        tok = ""
    if not tok:
        tok = secrets.token_urlsafe(32)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(DATA_DIR / "config.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"token": tok}, f)
    return tok


_ts_ip = {"ip": "", "at": 0.0}


def _tailscale_ip() -> str:
    """This PC's Tailscale IPv4 (cached a minute), or ''."""
    if time.monotonic() - _ts_ip["at"] < 60:
        return _ts_ip["ip"]
    ip = ""
    if shutil.which("tailscale"):
        try:
            r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5)
            ip = (r.stdout.strip().splitlines() or [""])[0] if r.returncode == 0 else ""
        except (subprocess.SubprocessError, OSError):
            ip = ""
    _ts_ip.update(ip=ip, at=time.monotonic())
    return ip


# One pairing code at a time: valid PAIR_TTL_S, replaced when a new one is made.
_pair = {"code": "", "until": 0.0}


def _pair_valid(code: str) -> bool:
    return bool(code) and bool(_pair["code"]) and time.monotonic() < _pair["until"] \
        and hmac.compare_digest(code.encode(), _pair["code"].encode())


def _installer(collector_url: str, token: str) -> bytes:
    """agent/install.sh with this collector's address and token filled in."""
    tpl = (AGENT_DIR / "install.sh").read_text()
    return (tpl.replace("@@COLLECTOR@@", shlex.quote(collector_url))
               .replace("@@TOKEN@@", shlex.quote(token))).encode()


def _html_attr(v: str) -> str:
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


# Who may talk to the collector at all: this PC and the Tailscale network.
# Anything else (home LAN, a café Wi-Fi the laptop joins) is refused unless
# --allow-lan is given: the token then travels in clear over plain HTTP.
_ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                 ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]


def _client_allowed(ip: str, allow_lan: bool) -> bool:
    if allow_lan:
        return True
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return any(a in n for n in _ALLOWED_NETS)


def _host_allowed(host: str, extra=()) -> bool:
    """Defeat DNS rebinding: a page on evil.example re-pointed at 127.0.0.1
    still sends `Host: evil.example`. Accept IP literals, localhost, this
    machine's name and Tailscale MagicDNS names only."""
    if not host:
        return False
    h = host.strip().lower()
    if h.startswith("["):                     # [::1]:8099
        h = h[1:h.find("]")] if "]" in h else h
    elif h.count(":") == 1:
        h = h.rsplit(":", 1)[0]
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    names = {"localhost", _HOSTNAME, *extra}
    return h in names or h.endswith(".ts.net") or h.endswith(".localhost")


_HOSTNAME = (os.uname().nodename if hasattr(os, "uname") else "").lower()
_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy",
     "default-src 'self'; script-src 'self' 'unsafe-inline'; "
     "style-src 'self' 'unsafe-inline'; "
     "font-src 'self'; img-src 'self' data:; connect-src 'self'; "
     "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
)


class Handler(BaseHTTPRequestHandler):
    token = ""
    stale_s = 120
    allow_lan = False
    extra_hosts = ()
    timeout = 30            # a client that stalls mid-request no longer pins a thread

    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype: str, cache: str = "no-store"):
        try:
            zipped = (len(body) > 1400 and not ctype.startswith("font/")
                      and "gzip" in (getattr(self, "headers", None) or {}).get("Accept-Encoding", ""))
            if zipped:      # JSON for 30 days of rows shrinks ~10x: much faster over Tailscale/mobile
                body = gzip.compress(body, 5)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            for k, v in _SECURITY_HEADERS:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Il browser ha chiuso la connessione prima della fine
            # (ricarica, cambio pagina, polling interrotto): innocuo.
            self.close_connection = True

    def _public_base(self) -> str:
        """http://<address>:<port> the phone should use: the Tailscale IP if any,
        else the address this request came in on (unless it is loopback)."""
        port = self.server.server_address[1]
        ip = _tailscale_ip()
        if ip:
            return f"http://{ip}:{port}"
        host = (self.headers.get("Host") or "").strip()
        name = host.rsplit(":", 1)[0].strip("[]").lower() if host else ""
        if name and name not in ("127.0.0.1", "::1", "localhost"):
            return f"http://{host}"
        return ""

    def _authorized(self):
        if not self.token:
            return True
        sent = self.headers.get("X-Token") or ""
        if hmac.compare_digest(sent.encode(), self.token.encode()):
            return True
        # the PC's own browser (localhost) may control without the token; _gate()
        # has already refused other websites (Origin) and rebinding (Host)
        return bool(self.client_address) and self.client_address[0] in ("127.0.0.1", "::1")

    def _gate(self, post=False) -> bool:
        """Checks every request must pass; answers 403 and returns False if not."""
        why = None
        if not _client_allowed(self.client_address[0] if self.client_address else "", self.allow_lan):
            why = "client not on localhost/Tailscale (use --allow-lan)"
        elif not _host_allowed(self.headers.get("Host", ""), self.extra_hosts):
            why = "unexpected Host header"
        elif post:
            origin = self.headers.get("Origin")
            # browsers always send Origin on cross-site POSTs; the phone sends none
            if origin and urlparse(origin).netloc.lower() != (self.headers.get("Host") or "").lower():
                why = "cross-origin request"
            # JSON only: a cross-site page cannot send this type without a CORS preflight
            elif (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                why = "Content-Type must be application/json"
        if why:
            self.close_connection = True
            self._send(403, why.encode(), "text/plain")
            return False
        return True

    def _read_json(self):
        """Parse the request body; on a bad length or bad JSON answer 400 and return None."""
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n < 0 or n > 8 * 1024 * 1024:
                raise ValueError("bad length")
            return json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, TypeError):
            self._send(400, b"bad request body", "text/plain")
            return None

    def do_POST(self):
        global _last_stress
        if not self._gate(post=True):
            return
        if self.path == "/control":
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            body = self._read_json()
            if body is None:
                return
            if not isinstance(body, dict):
                self._send(400, b"want object", "text/plain")
                return
            # validate everything before touching the shared state
            stress = ...
            if "stress" in body:
                req = body["stress"]
                if isinstance(req, dict):
                    try:
                        stress = {
                            "id": int(datetime.now(timezone.utc).timestamp()),
                            "budget_mb": max(1, min(int(req.get("budget_mb", 50)), 1000)),
                            "streams": max(1, min(int(req.get("streams", 3)), 16)),
                            "secs": max(5, min(int(req.get("secs", 15)), 120)),
                        }
                    except (TypeError, ValueError, OverflowError):
                        self._send(400, b"bad stress parameters", "text/plain")
                        return
                else:
                    stress = None  # cancel a pending test
            with _lock:
                if "stop" in body:
                    _control["stop"] = bool(body["stop"])
                if stress is not ...:
                    _control["stress"] = stress
                _save_control()
                state = dict(_control)
                state["last_stress"] = _last_stress
            self._send(200, json.dumps(state).encode(), "application/json")
            return
        if self.path == "/pair":
            # Only from this PC's own dashboard (or with the token): makes a fresh
            # pairing code and everything the "Add phone" dialog shows.
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            base = self._public_base()
            code = secrets.token_urlsafe(6)
            with _lock:
                _pair.update(code=code, until=time.monotonic() + PAIR_TTL_S)
            out = {"code": code, "expires_s": PAIR_TTL_S, "base": base}
            if base:
                page = f"{base}/p/{code}"
                out.update(page=page, command=f"curl -fsSL {page}/install.sh | bash", qr_svg=qr.svg(page))
            self._send(200, json.dumps(out).encode(), "application/json")
            return
        if self.path != "/ingest":
            self._send(404, b"not found", "text/plain")
            return
        if not self._authorized():
            self._send(403, b"bad token", "text/plain")
            return
        payload = self._read_json()
        if payload is None:
            return
        # Accept one sample (dict) or a batch (list of dicts, oldest first).
        items = payload if isinstance(payload, list) else [payload]
        items = [_clean({k: v for k, v in x.items() if k not in _SERVER_ONLY})
                 for x in items if isinstance(x, dict)]
        # a clock far in the future would pin the "live" view as connected forever
        horizon = datetime.now(timezone.utc) + timedelta(days=1)
        items = [x for x in items if (_parse_ts(x.get("timestamp")) or horizon) < horizon
                 or x.get("timestamp") is None]
        if not items:
            self._send(400, b"want object or array", "text/plain")
            return
        for it in items:
            it.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        with _lock:
            try:
                # catch-up re-sends of samples we already hold are acked but not stored again
                fresh = _store_add(items, persist=_append_many)
                for it in fresh:
                    if it.get("kind") == "stress_result":
                        _last_stress = it
                        pend = _control.get("stress")
                        if pend and it.get("stress_id") == pend.get("id"):
                            _control["stress"] = None  # one-shot: command fulfilled
                            _save_control()
            except OSError as e:
                self._send(500, f"store error: {e}".encode(), "text/plain")
                return
            # the live view shows the last radio sample (or stop notice), not a stress result
            last = next((x for x in reversed(items) if x.get("kind") != "stress_result"), None)
            if last is not None:
                _latest["ts"] = _parse_ts(last.get("timestamp")) or datetime.now(timezone.utc)
                _latest["fields"] = last
                _latest["source"] = str(last.get("source", "phone"))
            resp = {"ok": True, "n": len(items), "stop": bool(_control.get("stop")),
                    "stress": _control.get("stress")}
        _check_alerts(fresh)
        self._send(200, json.dumps(resp).encode(), "application/json")

    def do_GET(self):
        if not self._gate():
            return
        route = urlparse(self.path)
        path = route.path
        if path in ("/", "/index.html"):
            try:
                self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, b"dashboard.html missing", "text/plain")
            return
        if path == "/stats":
            try:
                self._send(200, STATS_HTML.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, b"stats.html missing", "text/plain")
            return
        if path == "/explore":
            try:
                self._send(200, EXPLORE_HTML.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, b"explore.html missing", "text/plain")
            return
        if path.startswith("/p/"):
            # Pairing link: the page a phone opens from the QR code, or the
            # installer that the command on that page pipes into bash.
            parts = path.split("/")
            code = parts[2] if len(parts) > 2 else ""
            if not _pair_valid(code):
                self._send(404, "Link scaduto: premi di nuovo \"Aggiungi telefono\" sul PC.\n"
                                "Link expired: press \"Add phone\" again on the PC.\n".encode(),
                           "text/plain; charset=utf-8")
                return
            base = self._public_base() or f"http://{self.headers.get('Host', '')}"
            if len(parts) == 4 and parts[3] == "install.sh":
                self._send(200, _installer(base, self.token), "text/x-shellscript; charset=utf-8")
                return
            if len(parts) == 3:
                page = f"{base}/p/{code}"
                html = (PAIR_HTML.read_text()
                        .replace("@@COMMAND@@", _html_attr(f"curl -fsSL {page}/install.sh | bash"))
                        .replace("@@TOKEN_JSON@@", json.dumps(self.token).replace("<", "\\u003c")))
                self._send(200, html.encode(), "text/html; charset=utf-8")
                return
            self._send(404, b"not found", "text/plain")
            return
        if path.startswith("/agent/"):
            # The phone downloads (and on every start updates) its code from here.
            name = path[len("/agent/"):]
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            if name not in AGENT_FILES:
                self._send(404, b"not found", "text/plain")
                return
            try:
                self._send(200, (AGENT_DIR / name).read_bytes(), "text/plain; charset=utf-8")
            except OSError:
                self._send(404, b"not found", "text/plain")
            return
        if path.startswith("/fonts/"):
            # only plain file names from collector/fonts: no "..", no sub-folders
            name = path[len("/fonts/"):]
            ctype = _FONT_TYPES.get(Path(name).suffix)
            f = FONTS_DIR / name
            if ctype and "/" not in name and not name.startswith(".") and f.is_file():
                self._send(200, f.read_bytes(), ctype, cache="public, max-age=604800")
            else:
                self._send(404, b"not found", "text/plain")
            return
        if path == "/history":
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            try:
                days = int(parse_qs(route.query).get("days", ["30"])[0])
            except ValueError:
                days = 30
            days = max(1, min(days, 365))
            data = _history(days)   # computed outside _lock: ingest never waits on it
            self._send(200, json.dumps(data, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")
            return
        if path == "/recent":
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            q = parse_qs(route.query)
            try:
                n = int(q.get("n", ["200"])[0])
            except ValueError:
                n = 200
            n = max(1, min(n, 20000))
            try:
                days = int(q.get("days", ["2"])[0])
            except ValueError:
                days = 2
            days = max(1, min(days, 365))
            if "meta" in q:
                rows, total = _recent(n, days, with_total=True)
                # total = rows in the window; samples = raw samples they stand for
                samples = sum(_w(d) for _dt, d in _load_samples(days) if _is_signal_sample(d))
                rows = {"total": total, "samples": samples, "rows": rows}
            else:
                rows = _recent(n, days)
            self._send(200, json.dumps(rows, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")
            return
        if path == "/control":
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            with _lock:
                state = dict(_control)
                state["last_stress"] = _last_stress
            self._send(200, json.dumps(state).encode(), "application/json")
            return
        if path == "/data":
            if not self._authorized():
                self._send(403, b"bad token", "text/plain")
                return
            with _lock:
                ts, fields, src = _latest["ts"], dict(_latest["fields"]), _latest["source"]
            out = {"timestamp": datetime.now(timezone.utc).isoformat(), "reachable": False}
            if ts is not None:
                age = (datetime.now(timezone.utc) - ts).total_seconds()
                out["reachable"] = age <= self.stale_s
                out["age_s"] = round(age)
                out["source"] = src     # the page builds the label in its own language
                out["fields"] = fields
                out["errors"] = {}
            self._send(200, json.dumps(out, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")
            return
        self._send(404, b"not found", "text/plain")


def _tailscale_reminder():
    """Remind to turn Tailscale on. Tailscale is kept off by default on this PC
    (no 24/7 background use); without it the phone can't deliver from outside."""
    if not shutil.which("tailscale"):
        return
    up = False
    ip = ""
    try:
        r = subprocess.run(["tailscale", "status"], capture_output=True,
                           text=True, timeout=5)
        up = r.returncode == 0
        if up:
            ipr = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                                text=True, timeout=5)
            ip = ipr.stdout.strip().splitlines()[0] if ipr.stdout.strip() else ""
    except (subprocess.SubprocessError, OSError):
        return
    print("-" * 60)
    if up:
        print(f"✓ Tailscale ATTIVO" + (f"  (IP: {ip})" if ip else ""))
        print(f"  Il telefono ti raggiunge da fuori su http://{ip or '<IP>'}:{{porta}}")
    else:
        print("⚠  Tailscale è SPENTO — il telefono NON potrà mandarti i dati da fuori.")
        print("   Accendilo prima:")
        print("     sudo systemctl start tailscaled   (poi, se serve: sudo tailscale up)")
        print("   In LAN/localhost il collector funziona comunque.")
    print("-" * 60)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--bind", default="0.0.0.0",
                    help="0.0.0.0 so the phone can reach it over Tailscale/LAN")
    ap.add_argument("--token", default="",
                    help="shared secret the phone must send (X-Token). Default: $POCKET_WIFI_TOKEN, "
                         "else the one saved in data/config.json (created on first run)")
    ap.add_argument("--allow-lan", action="store_true",
                    help="accetta client anche fuori da localhost/Tailscale (LAN): token in chiaro su HTTP")
    ap.add_argument("--allow-host", action="append", default=[],
                    help="nome host in più accettato nell'header Host (es. un alias in /etc/hosts)")
    ap.add_argument("--stale", type=int, default=120,
                    help="seconds without a sample before the phone is shown as 'fermo'")
    ap.add_argument("--notify-url", default="",
                    help="URL per notifiche push (es. https://ntfy.sh/tuo-topic-segreto)")
    ap.add_argument("--offline-min", type=int, default=60,
                    help="minuti senza dati prima dell'avviso OFFLINE (default 60)")
    ap.add_argument("--auto-stress", default="",
                    help="ore locali per stress test automatici, es. '13,21' (vuoto = off)")
    ap.add_argument("--auto-stress-mb", type=int, default=50,
                    help="budget MB per ogni stress test automatico (default 50)")
    ap.add_argument("--no-compact", action="store_true",
                    help="non fondere i campioni simili (tieni ogni campione grezzo)")
    args = ap.parse_args()

    args.token = _resolve_token(args.token)
    if len(args.token) < 20:
        print("ATTENZIONE: token corto. Generane uno robusto con:  python3 -c 'import secrets; print(secrets.token_urlsafe(32))'")

    global NOTIFY_URL, OFFLINE_MIN
    NOTIFY_URL = args.notify_url
    OFFLINE_MIN = args.offline_min

    _load_control()
    t0 = time.monotonic()
    print("Carico i dati salvati...", flush=True)
    _ensure_loaded()
    print(f"  {len(_samples)} record in {time.monotonic() - t0:.1f}s")
    if not args.no_compact:
        marker = DATA_DIR / ".compacted"
        backup = None if marker.exists() else DATA_DIR / f"raw_backup_{datetime.now():%Y%m%d_%H%M}"
        b, a = compact(backup_dir=backup)
        if backup is not None:
            marker.write_text(datetime.now(timezone.utc).isoformat())
            print(f"  prima pulizia: file originali spostati in {backup.name}/ (cancellala quando ti fidi)")
        print(f"  compattati: {b} → {a} record (campioni simili fusi, ultime {COMPACT_KEEP_RAW_H}h intatte)")
        threading.Thread(target=_compactor, daemon=True).start()
    _seed_latest()
    if _control.get("stop"):
        print("NB: flag STOP attivo → il sensore si fermerà/resterà fermo. "
              "Per riattivarlo: dashboard 'Riprendi' o POST /control {\"stop\":false}.")
    _tailscale_reminder()

    Handler.token = args.token
    Handler.stale_s = args.stale
    Handler.allow_lan = args.allow_lan
    Handler.extra_hosts = tuple(h.lower() for h in args.allow_host)
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    print(f"Collector in ascolto su {args.bind}:{args.port}")
    print(f"Dashboard:  http://127.0.0.1:{args.port}   (per collegare un telefono: \"Aggiungi telefono\")")
    if NOTIFY_URL:
        threading.Thread(target=_offline_monitor, daemon=True).start()
        print(f"Notifiche: ON (offline > {OFFLINE_MIN} min, surriscaldamento, SIM persa)")
    if args.auto_stress:
        hrs = [int(x) for x in args.auto_stress.split(",") if x.strip().isdigit()]
        if hrs:
            threading.Thread(target=_auto_stress_scheduler, args=(hrs, args.auto_stress_mb), daemon=True).start()
            print(f"Stress test automatici: ore {hrs} ({args.auto_stress_mb} MB l'uno)")
    print("Ctrl-C per fermare.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nchiuso.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
