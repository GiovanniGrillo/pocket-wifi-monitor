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


if __name__ == "__main__":
    unittest.main()
