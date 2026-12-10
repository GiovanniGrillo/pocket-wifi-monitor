import hmac
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "collector"))
import collector


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = collector.DATA_DIR
        collector.DATA_DIR = Path(self.tmp.name)
        collector._store["loaded"] = False

    def tearDown(self):
        collector.DATA_DIR = self.old_dir
        collector._store["loaded"] = False
        self.tmp.cleanup()

    def write(self, records):
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        with open(collector.DATA_DIR / f"remote_{day}.jsonl", "w") as f:
            for r in records:
                f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def ts(self, minutes_ago):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()

    def test_clean_coerces_and_drops_bad_fields(self):
        d = collector._clean({"sig_rsrp": "--90", "sig_rsrq": "-11", "source": ["x"],
                              "operator": {"a": 1}, "network_type": 5})
        self.assertNotIn("sig_rsrp", d)
        self.assertEqual(d["sig_rsrq"], -11)
        self.assertNotIn("source", d)
        self.assertNotIn("operator", d)
        self.assertEqual(d["network_type"], "5")

    def test_malformed_records_do_not_break_history(self):
        self.write([
            {"source": "p", "timestamp": self.ts(3), "sig_rsrp": -100, "http_ok": True},
            {"source": "p", "timestamp": self.ts(2), "sig_rsrp": "--90"},
            {"source": ["x"], "timestamp": self.ts(1), "sig_band": ["a"]},
            "[1, 2, 3]",
            "not json",
        ])
        h = collector._history(1)
        self.assertEqual(h["n"], 3)
        self.assertEqual(h["rsrp"]["median"], -100)
        self.assertEqual(len(collector._recent(10, 1)), 3)

    def test_events_are_not_counted_as_samples(self):
        self.write([
            {"source": "p", "timestamp": self.ts(3), "sig_rsrp": -95, "http_ok": True},
            {"source": "p", "timestamp": self.ts(2), "kind": "stress_result", "stress_id": 1},
            {"source": "p", "timestamp": self.ts(1), "agent_status": "stopped"},
        ])
        self.assertEqual(collector._history(1)["n"], 1)
        rows, total = collector._recent(10, 1, with_total=True)
        self.assertEqual((len(rows), total), (1, 1))

    def test_duplicate_resends_are_counted_once(self):
        t = self.ts(1)
        self.write([{"source": "p", "timestamp": t, "sig_rsrp": -95}] * 3)
        self.assertEqual(collector._history(1)["n"], 1)

    def sample(self, minutes_ago, rsrp=-95, ok=True, cell=1):
        return {"source": "p", "timestamp": self.ts(minutes_ago), "sig_rsrp": rsrp, "sig_rsrq": -10,
                "sig_quality": "fair", "sig_band": "B20", "sig_cell_id": cell, "http_ok": ok,
                "http_ms": 80.0}

    def test_ingest_drops_resent_samples(self):
        s = self.sample(5)
        self.assertEqual(len(collector._store_add([s, dict(s)], persist=collector._append_many)), 1)
        self.assertEqual(collector._store_add([dict(s)], persist=collector._append_many), [])
        lines = sum(p.read_text().count("\n") for p in collector.DATA_DIR.glob("remote_*.jsonl"))
        self.assertEqual(lines, 1)

    def test_failed_write_is_not_marked_seen(self):
        def boom(_):
            raise OSError("disk full")
        s = self.sample(5)
        with self.assertRaises(OSError):
            collector._store_add([s], persist=boom)
        self.assertEqual(len(collector._store_add([dict(s)])), 1)

    def test_compaction_merges_stable_runs_and_keeps_counts(self):
        # 40 near-identical samples 30 s apart, well in the past, then a change
        base = 60 * 24 + 30   # start of the run, in minutes ago
        recs = [self.sample(base - i * 0.5, rsrp=-95 + (i % 3) - 1) for i in range(40)]
        recs += [self.sample(base - 21, rsrp=-110, ok=False)]
        # keep the run inside one local hour
        t0 = (datetime.now().astimezone() - timedelta(days=1)).replace(minute=2, second=0, microsecond=0)
        for i, r in enumerate(recs):
            r["timestamp"] = (t0 + timedelta(seconds=30 * i)).astimezone(timezone.utc).isoformat()
        self.write(recs)
        before = collector._history(3)
        b, a = collector.compact(keep_raw_hours=1)
        self.assertEqual((b, a), (41, 2))
        after = collector._history(3)
        for k in ("n", "uplink_ok_pct", "pct_ok_quality"):
            self.assertEqual(before[k], after[k], k)
        self.assertEqual(before["rsrp"]["median"], after["rsrp"]["median"])
        self.assertEqual((after["rsrp"]["min"], after["rsrp"]["max"]), (-110, -94))
        # survives a reload from disk, and a second pass changes nothing
        collector._store["loaded"] = False
        self.assertEqual(collector._history(3)["n"], 41)
        self.assertEqual(collector.compact(keep_raw_hours=1), (2, 2))
        rows = collector._recent(10, 3)
        self.assertEqual(rows[1]["n"], 40)
        # the phone re-sending its whole outbox after the restart adds nothing
        self.assertEqual(collector._store_add([dict(r) for r in recs]), [])
        self.assertEqual(collector._history(3)["n"], 41)

    def test_compaction_splits_on_cell_change_and_gaps(self):
        t0 = (datetime.now().astimezone() - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        recs = []
        for i, (off, cell) in enumerate([(0, 1), (30, 1), (60, 2), (90, 2), (900, 2)]):
            r = self.sample(0, cell=cell)
            r["timestamp"] = (t0 + timedelta(seconds=off)).astimezone(timezone.utc).isoformat()
            recs.append(r)
        self.write(recs)
        self.assertEqual(collector.compact(keep_raw_hours=1), (5, 3))

    def test_recent_data_is_left_raw(self):
        self.write([self.sample(m) for m in (3, 2.5, 2, 1.5, 1)])
        self.assertEqual(collector.compact(keep_raw_hours=6), (5, 5))

    def test_clean_keeps_markup_out_of_numeric_fields(self):
        d = collector._clean({"batt_temp": "<img src=x onerror=alert(1)>", "http_code": "204",
                              "sig_band": "x" * 500, "extra": {"a": 1}, "http_ms": float("nan")})
        self.assertNotIn("batt_temp", d)
        self.assertEqual(d["http_code"], 204)
        self.assertEqual(len(d["sig_band"]), collector._MAX_TEXT)
        self.assertNotIn("extra", d)
        self.assertNotIn("http_ms", d)

    def test_host_and_client_checks(self):
        for h in ("127.0.0.1:8099", "localhost:8099", "[::1]:8099", "100.100.1.2:8099", "pc.tail1234.ts.net"):
            self.assertTrue(collector._host_allowed(h), h)
        for h in ("evil.example", "evil.example:8099", ""):
            self.assertFalse(collector._host_allowed(h), h)
        self.assertTrue(collector._client_allowed("127.0.0.1", False))
        self.assertTrue(collector._client_allowed("100.101.102.103", False))
        self.assertFalse(collector._client_allowed("192.168.1.20", False))
        self.assertTrue(collector._client_allowed("192.168.1.20", True))


class HttpGateTests(unittest.TestCase):
    """End to end: what a hostile web page in the PC's browser can and cannot do."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = (collector.DATA_DIR, collector.CONTROL_FILE)
        collector.DATA_DIR = Path(cls.tmp.name)
        collector.CONTROL_FILE = collector.DATA_DIR / "control.json"
        collector._store["loaded"] = False
        collector.Handler.token = "t" * 32
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), collector.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        collector.DATA_DIR, collector.CONTROL_FILE = cls.old
        collector._store["loaded"] = False
        collector.Handler.token = ""
        cls.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def test_cross_site_post_is_refused(self):
        body = json.dumps({"stress": {"budget_mb": 1000}})
        st, _ = self.req("POST", "/control", body, {"Origin": "https://evil.example",
                                                    "Content-Type": "application/json"})
        self.assertEqual(st, 403)
        st, _ = self.req("POST", "/control", body, {"Content-Type": "text/plain"})
        self.assertEqual(st, 403)

    def test_dns_rebinding_host_is_refused(self):
        st, _ = self.req("GET", "/data", headers={"Host": "evil.example:%d" % self.port})
        self.assertEqual(st, 403)

    def test_same_origin_dashboard_and_phone_still_work(self):
        host = "127.0.0.1:%d" % self.port
        st, _ = self.req("POST", "/control", json.dumps({"stop": False}),
                         {"Origin": "http://" + host, "Content-Type": "application/json"})
        self.assertEqual(st, 200)
        sample = {"source": "p", "timestamp": datetime.now(timezone.utc).isoformat(), "sig_rsrp": -90}
        st, _ = self.req("POST", "/ingest", json.dumps([sample]),
                         {"Content-Type": "application/json", "X-Token": "t" * 32})
        self.assertEqual(st, 200)
        st, body = self.req("GET", "/data")
        self.assertEqual(st, 200)


class PairingTests(HttpGateTests):
    """The "Add phone" flow: pairing code, installer, agent files, gzip."""

    def setUp(self):
        collector._tailscale_ip = lambda: "100.100.1.2"

    def tearDown(self):
        collector._tailscale_ip = self._orig_ts

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._orig_ts = collector._tailscale_ip

    def pair(self):
        st, body = self.req("POST", "/pair", "{}", {"Content-Type": "application/json"})
        self.assertEqual(st, 200)
        return json.loads(body)

    def test_pair_gives_command_page_and_qr(self):
        p = self.pair()
        self.assertTrue(p["page"].startswith("http://100.100.1.2:"))
        self.assertEqual(p["command"], f"curl -fsSL {p['page']}/install.sh | bash")
        self.assertTrue(p["qr_svg"].startswith("<svg"))
        code = p["code"]
        st, html = self.req("GET", f"/p/{code}")
        self.assertEqual(st, 200)
        self.assertIn(p["command"].encode(), html)
        st, script = self.req("GET", f"/p/{code}/install.sh")
        self.assertEqual(st, 200)
        self.assertIn(b"TOKEN=" + ("t" * 32).encode(), script)
        self.assertIn(b"COLLECTOR=http://100.100.1.2:", script)
        self.assertNotIn(b"@@", script)

    def test_old_or_wrong_code_is_refused(self):
        old = self.pair()["code"]
        self.pair()                                    # a new code replaces the old one
        self.assertEqual(self.req("GET", f"/p/{old}/install.sh")[0], 404)
        self.assertEqual(self.req("GET", "/p/nope/install.sh")[0], 404)
        p = self.pair()
        collector._pair["until"] = 0                   # expired
        self.assertEqual(self.req("GET", f"/p/{p['code']}")[0], 404)

    def test_pairing_needs_this_pc_or_the_token(self):
        # a POST from another site is refused by the gate before anything else
        st, _ = self.req("POST", "/pair", "{}", {"Content-Type": "application/json",
                                                 "Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_phone_without_token_needs_the_code(self):
        """Seen from a Tailscale device (no localhost exemption): the pairing link
        works with its code alone, the agent files only with the token."""
        orig = collector.Handler._authorized
        code = self.pair()["code"]                     # made from the PC itself
        collector.Handler._authorized = lambda h: hmac.compare_digest(
            (h.headers.get("X-Token") or "").encode(), h.token.encode())
        try:
            self.assertEqual(self.req("POST", "/pair", "{}", {"Content-Type": "application/json"})[0], 403)
            self.assertEqual(self.req("GET", f"/p/{code}/install.sh")[0], 200)
            self.assertEqual(self.req("GET", "/agent/phone_agent.py")[0], 403)
            self.assertEqual(self.req("GET", "/agent/phone_agent.py",
                                      headers={"X-Token": "t" * 32})[0], 200)
        finally:
            collector.Handler._authorized = orig

    def test_pairing_progress_follows_the_phone(self):
        p = self.pair()
        self.assertTrue(set(p["code"]) <= set(collector._PAIR_ALPHABET))   # easy to type
        step = lambda: json.loads(self.req("GET", "/pair")[1])["step"]
        self.assertEqual(step(), "waiting")
        self.req("GET", f"/p/{p['code']}")
        self.assertEqual(step(), "opened")
        self.req("GET", f"/p/{p['code']}/install.sh")
        self.assertEqual(step(), "installing")
        from datetime import datetime, timezone
        sample = {"timestamp": datetime.now(timezone.utc).isoformat(), "source": "new-phone", "sig_rsrp": -90}
        self.req("POST", "/ingest", json.dumps(sample), {"Content-Type": "application/json"})
        self.assertEqual(step(), "connected")
        self.req("GET", f"/p/{p['code']}")                 # never goes back
        self.assertEqual(step(), "connected")
        collector._pair["until"] = 0
        self.assertEqual(step(), "expired")

    def test_agent_files_whitelist(self):
        st, body = self.req("GET", "/agent/phone_agent.py")
        self.assertEqual(st, 200)
        self.assertIn(b"def main", body)
        for bad in ("/agent/install.sh", "/agent/..%2fcollector%2fcollector.py", "/agent/"):
            self.assertEqual(self.req("GET", bad)[0], 404, bad)

    def test_large_json_is_gzipped(self):
        import gzip as gz
        st, body = self.req("GET", "/agent/phone_agent.py", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(st, 200)
        self.assertIn(b"def main", gz.decompress(body))


class LiveViewTests(HttpGateTests):
    """/data is what the Overview shows as "now"."""

    def post(self, sample):
        return self.req("POST", "/ingest", json.dumps(sample), {"Content-Type": "application/json"})

    def test_late_old_sample_does_not_turn_the_phone_offline(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        self.post({"timestamp": now.isoformat(), "source": "phone", "sig_rsrp": -90})
        self.post({"timestamp": (now - timedelta(days=2)).isoformat(), "source": "phone", "sig_rsrp": -111})
        d = json.loads(self.req("GET", "/data")[1])
        self.assertTrue(d["reachable"])
        self.assertEqual(d["fields"]["sig_rsrp"], -90)

    def test_missing_timestamp_means_now(self):
        st, _ = self.post({"timestamp": None, "source": "phone-null-ts", "sig_rsrp": -95})
        self.assertEqual(st, 200)
        rows = json.loads(self.req("GET", "/recent?n=50&days=1")[1])
        self.assertTrue(any(r["rsrp"] == -95 for r in rows))


class TokenTests(unittest.TestCase):
    def test_token_is_created_once_and_private(self):
        with tempfile.TemporaryDirectory() as d:
            old, collector.DATA_DIR = collector.DATA_DIR, Path(d)
            env = os.environ.pop("POCKET_WIFI_TOKEN", None)
            try:
                t1 = collector._resolve_token("")
                self.assertGreaterEqual(len(t1), 40)
                self.assertEqual(collector._resolve_token(""), t1)
                self.assertEqual(os.stat(Path(d) / "config.json").st_mode & 0o777, 0o600)
                self.assertEqual(collector._resolve_token("given"), "given")
            finally:
                collector.DATA_DIR = old
                if env is not None:
                    os.environ["POCKET_WIFI_TOKEN"] = env


class QrTests(unittest.TestCase):
    def test_matches_reference_encoder(self):
        """Bit-for-bit equal to qrencode for some mask (when qrencode is installed)."""
        import shutil
        import subprocess
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "collector"))
        import qr
        if not shutil.which("qrencode"):
            self.skipTest("qrencode not installed")
        for text in ("a", "http://100.64.0.1:8099/p/Ab3_xY9q", "x" * 80, "y" * 106):
            out = subprocess.run(["qrencode", "-l", "M", "-8", "-m", "0", "-t", "ASCII", "-o", "-", text],
                                 capture_output=True, text=True).stdout.splitlines()
            ref = [[line[i] == "#" for i in range(0, len(line), 2)] for line in out if line]
            self.assertTrue(any(qr._matrix(text, mask=m) == ref for m in range(8)), text)

    def test_too_long_is_an_error(self):
        import qr
        with self.assertRaises(ValueError):
            qr.svg("z" * 107)


if __name__ == "__main__":
    unittest.main()
