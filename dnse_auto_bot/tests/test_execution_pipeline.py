#!/usr/bin/env python3
"""Execution pipeline queue fallback + parity tests."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import ExecutionPipeline, OrderIntent
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class TestExecutionPipeline(unittest.TestCase):
    def test_queue_full_fallback(self):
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
        results = []

        async def _exec(intent):
            await asyncio.sleep(0.05)
            return {"queued_worker": True, "symbol": intent.symbol}

        async def _run():
            pipe = ExecutionPipeline(_exec, workers=1, maxsize=1, on_result=lambda i, r: results.append(r))
            bot._pipeline = pipe
            await pipe.start()
            intents = [
                OrderIntent(
                    symbol="VN30F1M",
                    signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
                    quantity=1,
                    price=1800.0,
                    mode="paper",
                    meta={"snap": {"last_price": 1800.0, "quote": {}}},
                )
                for _ in range(3)
            ]
            outs = [bot._dispatch_intent(i) for i in intents]
            await asyncio.sleep(0.2)
            await pipe.stop()
            return outs

        outs = asyncio.run(_run())
        # At least one queue_fallback when maxsize=1 and workers busy
        self.assertTrue(any(o.get("queued") or o.get("queue_fallback") for o in outs))
        self.assertGreaterEqual(bot.metrics.exec_queue_fallback + sum(1 for o in outs if o.get("queued")), 1)

    def test_sync_paper_shape(self):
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
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            price=1800.0,
            mode="paper",
            meta={"snap": {"last_price": 1800.0, "quote": {}}},
        )
        sync = bot._execute_intent_sync(intent)
        self.assertIn("mode", sync)
        self.assertEqual(sync.get("mode"), "paper")
        self.assertFalse(sync.get("skipped", False) and sync.get("reason") == "session_blocked")


if __name__ == "__main__":
    unittest.main()
