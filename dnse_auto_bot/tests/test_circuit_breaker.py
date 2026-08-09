#!/usr/bin/env python3
"""Unit tests for reconcile circuit breaker."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.circuit_breaker import CircuitBreaker
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.strategy import HoldStrategy, TradeSignal


class TestCircuitBreakerUnit(unittest.TestCase):
    def test_trip_and_cooldown(self):
        cb = CircuitBreaker(threshold=3, cooldown_sec=0.2)
        self.assertFalse(cb.record_failure("a"))
        self.assertFalse(cb.record_failure("b"))
        self.assertTrue(cb.record_failure("c"))
        self.assertTrue(cb.is_open)
        self.assertTrue(cb.trading_paused)
        time.sleep(0.25)
        self.assertFalse(cb.is_open)
        cb.record_success()
        self.assertEqual(cb.failures, 0)

    def test_success_resets(self):
        cb = CircuitBreaker(threshold=2, cooldown_sec=60)
        cb.record_failure("x")
        cb.record_success()
        self.assertEqual(cb.failures, 0)
        self.assertFalse(cb.is_open)


class TestBotCircuitDispatch(unittest.TestCase):
    def test_dispatch_skips_when_paused(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            max_loops=1,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            reconcile_fail_threshold=2,
            reconcile_pause_sec=60,
        )
        trader = MagicMock()
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        bot.reconcile_breaker.failures = 2
        bot.reconcile_breaker.opened_at = time.time()
        bot._trading_paused = True
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal.hold("x"),
            quantity=1,
            mode="paper",
        )
        out = bot._dispatch_intent(intent)
        self.assertTrue(out.get("skipped"))
        self.assertEqual(out.get("reason"), "circuit_open")

    def test_half_open_allows_dispatch_after_cooldown(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            reconcile_fail_threshold=2,
            reconcile_pause_sec=0.15,
        )
        trader = MagicMock()
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        bot.reconcile_breaker.failures = 2
        bot.reconcile_breaker.opened_at = time.time()
        bot._trading_paused = True
        self.assertTrue(bot.reconcile_breaker.trading_paused)
        time.sleep(0.2)
        self.assertFalse(bot.reconcile_breaker.trading_paused)
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal.hold("x"),
            quantity=1,
            mode="paper",
            meta={"snap": {"last_price": 1800.0, "quote": {}}},
        )
        out = bot._dispatch_intent(intent)
        self.assertNotEqual(out.get("reason"), "circuit_open")

    def test_half_open_reconcile_success_clears(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            use_exchange_tp_sl=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            reconcile_fail_threshold=2,
            reconcile_pause_sec=0.1,
        )
        trader = MagicMock()
        trader.get_positions.side_effect = RuntimeError("api down")
        trader.get_orders.return_value = []
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        bot.reconcile_exchange()
        bot.reconcile_exchange()
        self.assertTrue(bot._trading_paused)
        time.sleep(0.15)
        trader.get_positions.side_effect = None
        trader.get_positions.return_value = []
        out = bot.reconcile_exchange()
        self.assertFalse(out.get("trading_paused"))
        self.assertEqual(bot.reconcile_breaker.failures, 0)

    def test_half_open_reconcile_fail_reopens(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            use_exchange_tp_sl=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            reconcile_fail_threshold=2,
            reconcile_pause_sec=0.1,
        )
        trader = MagicMock()
        trader.get_positions.side_effect = RuntimeError("api down")
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        bot.reconcile_exchange()
        bot.reconcile_exchange()
        time.sleep(0.15)
        # Still failing — record_failure while half-open should keep pause
        bot.reconcile_exchange()
        self.assertTrue(bot._trading_paused)

    def test_reconcile_trips_breaker(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            reconcile_fail_threshold=2,
            reconcile_pause_sec=120,
        )
        trader = MagicMock()
        trader.get_positions.side_effect = RuntimeError("api down")
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        bot.reconcile_exchange()
        self.assertFalse(bot.reconcile_breaker.trading_paused)
        bot.reconcile_exchange()
        self.assertTrue(bot.reconcile_breaker.trading_paused)
        self.assertTrue(bot._trading_paused)


if __name__ == "__main__":
    unittest.main()
