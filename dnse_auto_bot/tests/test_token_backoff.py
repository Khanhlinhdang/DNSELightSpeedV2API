#!/usr/bin/env python3
"""Unit tests for TokenManager backoff."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.token_manager import TokenManager


class TestTokenBackoff(unittest.TestCase):
    def test_failure_sets_backoff(self):
        trader = MagicMock()
        trader.ensure_trading_token.side_effect = RuntimeError("imap timeout")
        alerts = []
        tm = TokenManager(
            trader,
            base_backoff_sec=1.0,
            max_backoff_sec=10.0,
            alert_after_failures=2,
            on_alert=lambda e, **kw: alerts.append((e, kw)),
        )
        with self.assertRaises(RuntimeError):
            tm.refresh()
        self.assertTrue(tm.in_backoff())
        self.assertEqual(tm.state.consecutive_failures, 1)
        with self.assertRaises(RuntimeError) as ctx:
            tm.refresh()  # blocked by backoff
        self.assertIn("backoff", str(ctx.exception).lower())
        # Force past backoff
        tm.state.next_retry_at = time.time() - 1
        with self.assertRaises(RuntimeError):
            tm.refresh()
        self.assertEqual(tm.state.consecutive_failures, 2)
        self.assertTrue(alerts)
        self.assertEqual(alerts[0][0], "token_refresh_failed")

    def test_success_resets_backoff(self):
        trader = MagicMock()
        trader.ensure_trading_token.side_effect = [
            RuntimeError("fail"),
            "tok-ok",
        ]
        tm = TokenManager(trader, base_backoff_sec=0.01, max_backoff_sec=1.0)
        with self.assertRaises(RuntimeError):
            tm.refresh()
        tm.state.next_retry_at = 0.0
        tok = tm.refresh()
        self.assertEqual(tok, "tok-ok")
        self.assertEqual(tm.state.consecutive_failures, 0)
        self.assertFalse(tm.in_backoff())

    def test_ensure_skips_when_fresh(self):
        trader = MagicMock()
        tm = TokenManager(trader)
        tm.state.token = "abc"
        tm.state.obtained_at = time.time()
        self.assertEqual(tm.ensure(), "abc")
        trader.ensure_trading_token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
