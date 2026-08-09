#!/usr/bin/env python3
"""PaperBroker session_ok sync with SessionWatcher."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.session_watch import SessionStatus
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class TestPaperSession(unittest.TestCase):
    def test_closed_blocks_paper(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            wait_for_session=True,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
        status = SessionStatus(
            is_open=False,
            phase="closed",
            reason="night",
            next_poll_seconds=60,
        )
        bot._apply_session_status(status)
        self.assertFalse(bot.paper.session_ok)
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            price=1800.0,
            mode="paper",
            meta={"snap": {"last_price": 1800.0}},
        )
        out = bot._execute_paper(intent)
        self.assertTrue(out.get("skipped"))
        self.assertEqual(out.get("reason"), "session_blocked")

    def test_open_allows_paper(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            wait_for_session=True,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
        status = SessionStatus(
            is_open=True,
            phase="continuous",
            reason="ok",
            next_poll_seconds=60,
        )
        bot._apply_session_status(status)
        self.assertTrue(bot.paper.session_ok)
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            price=1800.0,
            mode="paper",
            meta={"snap": {"last_price": 1800.0}},
        )
        out = bot._execute_paper(intent)
        self.assertFalse(out.get("skipped"))


if __name__ == "__main__":
    unittest.main()
