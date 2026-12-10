import gzip
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import phone_agent


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.saved = {k: getattr(phone_agent, k) for k in
                      ("DATA_DIR", "OUTBOX", "CURSOR", "ARCHIVE_DIR", "ROTATE_BYTES", "post")}
        phone_agent.DATA_DIR = d
        phone_agent.OUTBOX = d / "outbox.jsonl"
        phone_agent.CURSOR = d / "outbox.cursor"
        phone_agent.ARCHIVE_DIR = d / "archive"
        phone_agent.ROTATE_BYTES = 1000
        self.received = []
        self.up = True

        def fake_post(_c, _t, payload, timeout_s=20):
            if not self.up:
                return False, None
            self.received.extend(payload)
            return True, {"ok": True}
        phone_agent.post = fake_post

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(phone_agent, k, v)
        self.tmp.cleanup()

    def fill(self, n, start=0):
        for i in range(start, start + n):
            phone_agent.append_outbox({"timestamp": f"t{i}", "pad": "x" * 40})

    def archived(self):
        out = []
        for f in sorted(phone_agent.ARCHIVE_DIR.glob("*.gz")):
            with gzip.open(f, "rt") as g:
                out += [json.loads(line) for line in g]
        return out

    def test_delivered_outbox_is_archived_and_restarted(self):
        self.fill(40)
        sent, caught_up, backlog, _ = phone_agent.flush_outbox("http://pc", "tok")
        self.assertEqual((sent, caught_up, backlog), (40, True, 0))
        self.assertEqual(phone_agent.OUTBOX.stat().st_size, 0)
        self.assertEqual(phone_agent.CURSOR.read_text(), "0")
        self.assertEqual([d["timestamp"] for d in self.archived()], [f"t{i}" for i in range(40)])
        # new samples after the rotation are delivered normally, nothing re-sent
        self.fill(2, start=40)
        phone_agent.flush_outbox("http://pc", "tok")
        self.assertEqual(len(self.received), 42)

    def test_undelivered_outbox_is_never_rotated(self):
        self.up = False
        self.fill(40)
        phone_agent.flush_outbox("http://pc", "tok")
        self.assertGreater(phone_agent.OUTBOX.stat().st_size, 1000)
        self.assertFalse(phone_agent.ARCHIVE_DIR.exists())

    def test_old_archives_are_pruned(self):
        phone_agent.ARCHIVE_DIR.mkdir()
        old = phone_agent.ARCHIVE_DIR / "outbox_20200101_000000.jsonl.gz"
        old.write_bytes(b"")
        t = time.time() - (phone_agent.ARCHIVE_KEEP_DAYS + 1) * 86400
        os.utime(old, (t, t))
        self.fill(40)
        phone_agent.flush_outbox("http://pc", "tok")
        self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
