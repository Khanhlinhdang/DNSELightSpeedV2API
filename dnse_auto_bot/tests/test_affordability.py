#!/usr/bin/env python3
"""Unit tests for affordability preflight."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.affordability import evaluate_affordability
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.market_gates import MarketGateConfig
from dnse_auto_bot.risk import PortfolioRiskConfig, RiskProfile
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class TestEvaluateAffordability(unittest.TestCase):
    def test_underfunded(self):
        snap = evaluate_affordability(
            symbol="VN30F1M",
            side="NB",
            want_qty=1,
            ppse={"qmax_buy": 0},
            remain_secure=0,
            require_affordable=True,
        )
        self.assertFalse(snap.affordable)
        self.assertEqual(snap.reason, "underfunded")
        self.assertEqual(snap.effective_qty, 0)

    def test_ok(self):
        snap = evaluate_affordability(
            symbol="VN30F1M",
            side="NB",
            want_qty=1,
            ppse={"qmax_buy": 2},
            remain_secure=50_000_000,
            require_affordable=True,
        )
        self.assertTrue(snap.affordable)
        self.assertEqual(snap.effective_qty, 1)

    def test_dynamic_size(self):
        snap = evaluate_affordability(
            symbol="VN30F1M",
            side="NB",
            want_qty=3,
            ppse={"qmax_buy": 1},
            require_affordable=True,
            dynamic_size_to_qmax=True,
        )
        self.assertTrue(snap.affordable)
        self.assertEqual(snap.effective_qty, 1)
        self.assertEqual(snap.reason, "sized_to_qmax")


class TestBotAffordabilityGate(unittest.TestCase):
    def test_live_eval_skips_underfunded(self):
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            arm_when_funded=True,
            require_tradable=False,
            require_session=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            min_strategy_bars=0,
            closed_bar_only=False,
        )
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile.CONSERVATIVE,
            require_affordable=True,
            default_quantity=1,
            closed_bar_only=False,
        )

        class BuyOnce(HoldStrategy):
            def evaluate(self, ctx):
                return TradeSignal(action=ACTION_BUY, reason="test_buy")

        trader = MagicMock()
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 1000},
            "positions": [],
            "orders": [],
            "ppse": {"qmax_buy": 0, "qmax_sell": 0},
            "quote": {},
            "session": {},
            "last_price": 1800.0,
            "trade": {},
        }
        resolved = MagicMock()
        resolved.contract = "VN30F2509"
        resolved.trading = "VN30F1M"
        trader.resolve.return_value = resolved
        trader.is_tradable.return_value = True
        trader.get_ohlc.return_value = {
            "t": [1, 2, 3],
            "o": [1, 1, 1],
            "h": [1, 1, 1],
            "l": [1, 1, 1],
            "c": [1800.0, 1801.0, 1802.0],
        }

        bot = DerivativeAutoBot(cfg, strategy=BuyOnce(), portfolio_risk=risk, trader=trader)
        bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
        out = bot._evaluate_symbol(cfg.enabled_symbols()[0])
        self.assertEqual(out.get("execution", {}).get("reason"), "underfunded")
        self.assertTrue(out.get("execution", {}).get("arm_when_funded"))


class TestGateFailClosed(unittest.TestCase):
    def test_live_tradable_exception_blocks(self):
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            gate_fail_closed=True,
            require_tradable=True,
            require_session=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
        )
        trader = MagicMock()
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 0},
            "positions": [],
            "orders": [],
            "ppse": {},
            "quote": {},
            "session": {},
            "last_price": 1800.0,
        }
        resolved = MagicMock()
        resolved.contract = "X"
        resolved.trading = "VN30F1M"
        trader.resolve.return_value = resolved
        trader.is_tradable.side_effect = RuntimeError("secdef down")
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), trader=trader)
        out = bot._evaluate_symbol(cfg.enabled_symbols()[0])
        self.assertFalse(out["gate"]["ok"])
        self.assertTrue(out["execution"].get("skipped"))

    def test_paper_tradable_exception_fail_open(self):
        cfg = EngineConfig.of(
            mode="paper",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            gate_fail_closed=False,
            require_tradable=True,
            require_session=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            min_strategy_bars=0,
            max_loops=1,
        )
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile.CONSERVATIVE, closed_bar_only=False, require_affordable=False
        )
        trader = MagicMock()
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 0},
            "positions": [],
            "orders": [],
            "ppse": {"qmax_buy": 10},
            "quote": {},
            "session": {},
            "last_price": 1800.0,
            "trade": {},
        }
        resolved = MagicMock()
        resolved.contract = "X"
        resolved.trading = "VN30F1M"
        trader.resolve.return_value = resolved
        trader.is_tradable.side_effect = RuntimeError("secdef down")
        trader.get_ohlc.return_value = {
            "t": [1],
            "o": [1],
            "h": [1],
            "l": [1],
            "c": [1800.0],
        }
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), portfolio_risk=risk, trader=trader)
        out = bot._evaluate_symbol(cfg.enabled_symbols()[0])
        self.assertTrue(out["gate"]["ok"])


if __name__ == "__main__":
    unittest.main()
