#!/usr/bin/env python3
"""Unit tests: gates, position risk, OMS, backtest metrics, reconcile helpers."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.engine.market_gates import MarketGateConfig, evaluate_market_gates
from dnse_auto_bot.engine.oms import OrderManagementSystem, OmsStatus
from dnse_auto_bot.engine.position_risk import PositionRiskConfig, PositionRiskEngine
from dnse_auto_bot.strategy import ACTION_BUY, ACTION_SELL, EmaStrategy, TradeSignal


class TestMarketGates(unittest.TestCase):
    def test_allowlist(self):
        g = evaluate_market_gates(
            symbol="VN30F2M",
            cfg=MarketGateConfig(symbol_allowlist=["VN30F1M"], require_session=False),
        )
        self.assertFalse(g.ok)

    def test_halt_session(self):
        g = evaluate_market_gates(
            symbol="VN30F1M",
            session={"status": "HALTED"},
            cfg=MarketGateConfig(require_session=True),
        )
        self.assertFalse(g.ok)

    def test_tradable(self):
        g = evaluate_market_gates(
            symbol="VN30F1M",
            is_tradable=False,
            cfg=MarketGateConfig(require_session=False, require_tradable=True),
        )
        self.assertFalse(g.ok)


class TestPositionRisk(unittest.TestCase):
    def test_stop_loss_long(self):
        eng = PositionRiskEngine(PositionRiskConfig())
        sig = TradeSignal(action=ACTION_BUY, stop_loss=99.0, take_profit=110.0)
        eng.register_from_signal(symbol="VN30F1M", side="NB", quantity=1, entry_price=100.0, signal=sig)
        hit = eng.check("VN30F1M", last_price=98.5)
        self.assertIsNotNone(hit)
        self.assertTrue(hit.is_exit)

    def test_take_profit_short(self):
        eng = PositionRiskEngine()
        sig = TradeSignal(action=ACTION_SELL, stop_loss=105.0, take_profit=95.0)
        eng.register_from_signal(symbol="X", side="NS", quantity=1, entry_price=100.0, signal=sig)
        hit = eng.check("X", last_price=94.0)
        self.assertIsNotNone(hit)

    def test_trailing(self):
        eng = PositionRiskEngine()
        sig = TradeSignal(action=ACTION_BUY, meta={"trailing_stop_points": 2})
        eng.register_from_signal(symbol="X", side="NB", quantity=1, entry_price=100.0, signal=sig)
        self.assertIsNone(eng.check("X", last_price=103.0))
        hit = eng.check("X", last_price=100.5)
        self.assertIsNotNone(hit)


class TestOMS(unittest.TestCase):
    def test_reject_path(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl")
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")

            def place(*a, **k):
                raise RuntimeError("boom")

            out = oms.execute_live(
                intent,
                place=place,
                wait=lambda *a, **k: {},
                cancel=lambda *a, **k: {},
            )
            self.assertIn("error", out)
            self.assertEqual(intent.status, OmsStatus.REJECTED.value)

    def test_fill_path(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1900.0, mode="live")

            def place(*a, **k):
                return {"order_id": "1", "status": "New"}

            def wait(oid, timeout=1):
                return {"orderStatus": "Filled"}

            out = oms.execute_live(intent, place=place, wait=wait, cancel=lambda *a, **k: {})
            self.assertEqual(out["oms_status"], OmsStatus.FILLED.value)
            self.assertEqual(oms.fills, 1)


class TestBacktestMetrics(unittest.TestCase):
    def test_metrics_populated(self):
        closes = [100 + i * 0.3 for i in range(50)] + [115 - i * 0.4 for i in range(50)]
        ohlc = {
            "t": list(range(len(closes))),
            "o": closes,
            "h": [c + 0.2 for c in closes],
            "l": [c - 0.2 for c in closes],
            "c": closes,
            "v": [1] * len(closes),
        }
        result = run_backtest(
            EmaStrategy(3, 8),
            symbol="VN30F1M",
            contract="TEST",
            ohlc=ohlc,
            fee_points=0.05,
            min_bars=10,
        )
        self.assertEqual(result.bars, len(closes))
        self.assertIsInstance(result.equity_curve, list)
        self.assertGreaterEqual(result.winrate, 0.0)
        self.assertGreaterEqual(result.max_drawdown, 0.0)

    def test_hold_no_trades(self):
        ohlc = {
            "t": list(range(20)),
            "o": [100] * 20,
            "h": [101] * 20,
            "l": [99] * 20,
            "c": [100] * 20,
            "v": [1] * 20,
        }
        from dnse_auto_bot.strategy import HoldStrategy

        result = run_backtest(
            HoldStrategy(),
            symbol="VN30F1M",
            contract="TEST",
            ohlc=ohlc,
        )
        self.assertEqual(result.fills, 0)

    def test_rate_limit_skips(self):
        closes = [100 + (i % 10) for i in range(40)]
        ohlc = {
            "t": list(range(40)),
            "o": closes,
            "h": [c + 1 for c in closes],
            "l": [c - 1 for c in closes],
            "c": closes,
            "v": [1] * 40,
        }
        result = run_backtest(
            EmaStrategy(2, 5),
            symbol="VN30F1M",
            contract="TEST",
            ohlc=ohlc,
            min_bars=5,
            max_places_per_hour=1,
            min_place_interval_sec=0,
        )
        self.assertGreaterEqual(result.rate_limit_skips, 0)

    def test_portfolio_two_symbols(self):
        from dnse_auto_bot.engine.backtest import run_backtest_portfolio
        from dnse_auto_bot.strategy import HoldStrategy

        ohlc = {
            "t": list(range(15)),
            "o": [100] * 15,
            "h": [101] * 15,
            "l": [99] * 15,
            "c": [100] * 15,
            "v": [1] * 15,
        }
        port = run_backtest_portfolio(
            [
                {"symbol": "A", "contract": "A", "ohlc": ohlc, "strategy": HoldStrategy()},
                {"symbol": "B", "contract": "B", "ohlc": ohlc, "strategy": HoldStrategy()},
            ]
        )
        self.assertEqual(set(port.results), {"A", "B"})
        self.assertEqual(port.combined_fills, 0)


if __name__ == "__main__":
    unittest.main()
