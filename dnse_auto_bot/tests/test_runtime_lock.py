#!/usr/bin/env python3
"""Runtime lock smoke tests."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.position_risk import PositionBracket
from dnse_auto_bot.strategy import HoldStrategy


class TestRuntimeLock(unittest.TestCase):
    def test_lock_serializes_bracket_mutate(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=MagicMock())
        order = []

        def _mutate(tag: str) -> None:
            with bot._runtime_lock:
                order.append(f"{tag}:enter")
                br = PositionBracket(
                    symbol="VN30F1M",
                    side="LONG",
                    quantity=1,
                    entry_price=1800.0,
                )
                bot.position_risk.brackets["VN30F1M"] = br
                order.append(f"{tag}:exit")

        t1 = threading.Thread(target=_mutate, args=("a",))
        t2 = threading.Thread(target=_mutate, args=("b",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(len(order), 4)
        # No interleaving of enter/exit pairs
        self.assertTrue(
            (order[0].endswith(":enter") and order[1].endswith(":exit"))
            and (order[2].endswith(":enter") and order[3].endswith(":exit"))
        )

    def test_reconcile_and_dispatch_no_deadlock(self):
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            use_exchange_tp_sl=False,
            oms_resume_on_startup=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        trader = MagicMock()
        trader.get_positions.return_value = []
        trader.get_orders.return_value = []
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        out = bot.reconcile_exchange(startup=True)
        self.assertNotIn("error", out)
        from dnse_auto_bot.engine.execution import OrderIntent
        from dnse_auto_bot.strategy import TradeSignal

        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal.hold("x"),
            mode="paper",
        )
        bot._dispatch_intent(intent)  # should not hang


if __name__ == "__main__":
    unittest.main()
