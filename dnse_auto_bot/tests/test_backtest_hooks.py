#!/usr/bin/env python3
"""Backtest affordability / session opt-in hooks."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class BuyEvery(HoldStrategy):
    def evaluate(self, ctx):
        return TradeSignal(action=ACTION_BUY, side="NB", reason="buy")


class TestBacktestHooks(unittest.TestCase):
    def _ohlc(self, n: int = 5):
        return {
            "t": list(range(n)),
            "o": [1800.0] * n,
            "h": [1801.0] * n,
            "l": [1799.0] * n,
            "c": [1800.0 + i * 0.1 for i in range(n)],
            "v": [1] * n,
        }

    def test_afford_skips(self):
        res = run_backtest(
            BuyEvery(),
            symbol="VN30F1M",
            contract="VN30F1M",
            ohlc=self._ohlc(),
            quantity=1,
            closed_bar_only=False,
            require_affordable=True,
            ppse_by_symbol={"VN30F1M": {"qmax_buy": 0}},
        )
        self.assertEqual(res.fills, 0)
        self.assertGreater(res.afford_skips, 0)

    def test_session_skips(self):
        res = run_backtest(
            BuyEvery(),
            symbol="VN30F1M",
            contract="VN30F1M",
            ohlc=self._ohlc(),
            quantity=1,
            closed_bar_only=False,
            respect_session=True,
            session_open_fn=lambda _t: False,
        )
        self.assertEqual(res.fills, 0)
        self.assertGreater(res.session_skips, 0)

    def test_default_unchanged_fills(self):
        res = run_backtest(
            BuyEvery(),
            symbol="VN30F1M",
            contract="VN30F1M",
            ohlc=self._ohlc(),
            quantity=1,
            closed_bar_only=False,
        )
        self.assertGreaterEqual(res.fills, 1)
        self.assertEqual(res.afford_skips, 0)
        self.assertEqual(res.session_skips, 0)


if __name__ == "__main__":
    unittest.main()
