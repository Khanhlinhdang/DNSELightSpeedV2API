#!/usr/bin/env python3
"""correlation_id propagation tests."""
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
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class TestCorrelationId(unittest.TestCase):
    def test_intent_has_correlation_id(self):
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            mode="paper",
        )
        self.assertTrue(intent.correlation_id)
        self.assertEqual(intent.meta.get("correlation_id"), intent.correlation_id)

    def test_exec_result_emits_correlation(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            wait_for_session=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
        bot.paper.session_ok = True
        seen = {}

        def _cap(event, **payload):
            if event == "exec_result":
                seen.update(payload)

        bot.events.emit = _cap  # type: ignore
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            price=1800.0,
            mode="paper",
            meta={"snap": {"last_price": 1800.0}},
        )
        result = bot._execute_intent_sync(intent)
        bot._on_exec_result(intent, result)
        self.assertEqual(seen.get("correlation_id"), intent.correlation_id)


if __name__ == "__main__":
    unittest.main()
