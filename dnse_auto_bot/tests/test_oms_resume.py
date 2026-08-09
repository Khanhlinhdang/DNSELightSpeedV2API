#!/usr/bin/env python3
"""OMS resume_with_exchange_orders + startup reconcile tests."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.oms import OmsStatus, OrderManagementSystem
from dnse_auto_bot.strategy import HoldStrategy


class TestOmsResume(unittest.TestCase):
    def test_adopt_open_pending(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")
            intent.status = OmsStatus.ACK.value
            intent.order_id = "42"
            oms._persist(intent)
            out = oms.resume_with_exchange_orders(
                [{"id": "42", "orderStatus": "Pending", "filledQuantity": 0}]
            )
            self.assertIn(intent.id, out["adopted"])
            self.assertEqual(oms.intents[intent.id].status, OmsStatus.ACK.value)
            self.assertEqual(len(oms.open_intents()), 1)

    def test_stale_missing(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")
            intent.status = OmsStatus.ACK.value
            intent.order_id = "99"
            oms._persist(intent)
            out = oms.resume_with_exchange_orders([])
            self.assertEqual(oms.intents[intent.id].status, OmsStatus.CANCELLED.value)
            self.assertEqual(oms.intents[intent.id].error, "stale_missing")
            self.assertTrue(any(t["reason"] == "stale_missing" for t in out["terminalized"]))

    def test_filled_on_exchange(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=2, price=1.0, mode="live")
            intent.status = OmsStatus.ACK.value
            intent.order_id = "7"
            oms._persist(intent)
            oms.resume_with_exchange_orders(
                [{"id": "7", "orderStatus": "Filled", "filledQuantity": 2, "quantity": 2}]
            )
            self.assertEqual(oms.intents[intent.id].status, OmsStatus.FILLED.value)
            self.assertEqual(oms.intents[intent.id].filled_qty, 2)
            self.assertEqual(len(oms.open_intents()), 0)

    def test_orphan_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            cancelled = []
            out = oms.resume_with_exchange_orders(
                [{"id": "orphan1", "orderStatus": "New"}],
                cancel_orphans=True,
                cancel_fn=lambda oid: cancelled.append(oid),
            )
            self.assertEqual(cancelled, ["orphan1"])
            self.assertEqual(out["cancelled_orphans"], ["orphan1"])
            self.assertEqual(out["untracked_orders"], ["orphan1"])


class TestBotOmsResumeStartup(unittest.TestCase):
    def test_reconcile_startup_calls_resume(self):
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            oms_resume_on_startup=True,
            reconcile_cancel_orphans=True,
            use_exchange_tp_sl=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        trader = MagicMock()
        trader.get_positions.return_value = []
        trader.get_orders.return_value = [
            {"id": "orphan1", "orderStatus": "Pending"},
        ]
        cancelled = []
        trader.cancel.side_effect = lambda oid: cancelled.append(oid)
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        out = bot.reconcile_exchange(startup=True)
        self.assertIn("oms_resume", out)
        self.assertEqual(cancelled, ["orphan1"])
        self.assertEqual(out.get("cancelled_orphans"), ["orphan1"])


if __name__ == "__main__":
    unittest.main()
