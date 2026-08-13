#!/usr/bin/env python3
"""watch_health TTL + EventLogger rotate/redact."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.ops.watch_health import check_health
from dnse_auto_bot.runtime_helpers import EventLogger, HealthWriter


class TestWatchHealth(unittest.TestCase):
    def test_fresh_ok(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = Path(td) / "health.json"
            HealthWriter(path).write({"heartbeat_seconds": 30})
            self.assertEqual(check_health(path, heartbeat_seconds=30), 0)

    def test_stale_exit_2(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = Path(td) / "health.json"
            path.write_text(
                json.dumps({"ts": time.time() - 400, "heartbeat_seconds": 30}),
                encoding="utf-8",
            )
            self.assertEqual(check_health(path, heartbeat_seconds=30), 2)

    def test_missing_exit_2(self):
        self.assertEqual(check_health(Path("/no/such/health.json")), 2)


class TestEventLogger(unittest.TestCase):
    def test_redact_trading_token(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = Path(td) / "events.jsonl"
            log = EventLogger(path, also_log=False)
            log.emit("auth", trading_token="super-secret-token", otp="123456")
            log.close()
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("super-secret-token", text)
            self.assertNotIn("123456", text)
            row = json.loads(text.strip().splitlines()[-1])
            self.assertEqual(row["trading_token"], "***")
            self.assertEqual(row["otp"], "***")

    def test_rotate_when_over_size(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = Path(td) / "events.jsonl"
            log = EventLogger(path, also_log=False, max_bytes=200)
            log.emit("big", blob="x" * 180)
            log.emit("again", blob="y" * 180)
            log.close()
            archived = Path(str(path) + ".1")
            self.assertTrue(archived.exists())
            self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
