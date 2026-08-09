#!/usr/bin/env python3
"""Affordability shared path: eval meta + live executor reason codes."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.affordability import (
    evaluate_affordability,
    evaluate_affordability_from_ppse_payload,
    refresh_affordability_from_trader,
)
from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.market_gates import MarketGateConfig
from dnse_auto_bot.risk import PortfolioRiskConfig, RiskProfile
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


class TestSharedAffordHelpers(unittest.TestCase):
    def test_payload_matches_evaluate(self):
        a = evaluate_affordability(
            symbol="VN30F1M",
            side="NB",
            want_qty=1,
            ppse={"qmax_buy": 0},
            remain_secure=0,
            require_affordable=True,
        )
        b = evaluate_affordability_from_ppse_payload(
            symbol="VN30F1M",
            side="NB",
            want_qty=1,
            ppse={"qmaxBuy": 0},
            balances={"remainSecure": 0},
            require_affordable=True,
        )
        self.assertEqual(a.reason, b.reason)
        self.assertEqual(a.affordable, b.affordable)
        self.assertEqual(a.effective_qty, b.effective_qty)

    def test_refresh_from_trader(self):
        trader = MagicMock()
        trader.get_ppse.return_value = {"qmax_buy": 1, "qmax_sell": 0}
        trader.get_balances.return_value = {"remain_secure": 40_000_000}
        snap = refresh_affordability_from_trader(
            trader,
            symbol="VN30F1M",
            side="NB",
            want_qty=2,
            require_affordable=True,
            dynamic_size_to_qmax=True,
        )
        self.assertTrue(snap.affordable)
        self.assertEqual(snap.effective_qty, 1)
        self.assertEqual(snap.reason, "sized_to_qmax")


class TestLiveExecutorAfford(unittest.TestCase):
    def _bot(self, *, dynamic: bool = False):
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            arm_when_funded=False,
            require_tradable=False,
            require_session=False,
            dynamic_size_to_qmax=dynamic,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            min_strategy_bars=0,
            closed_bar_only=False,
        )
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile.CONSERVATIVE,
            require_affordable=True,
            default_quantity=2 if dynamic else 1,
            max_quantity_per_order=5,
            closed_bar_only=False,
        )
        trader = MagicMock()
        trader.get_position.return_value = None
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 0},
            "ppse": {"qmax_buy": 0},
            "quote": {"bid": 1800.0, "ask": 1800.1},
            "last_price": 1800.0,
        }
        trader.get_ppse.return_value = {"qmax_buy": 0, "qmax_sell": 0}
        trader.get_balances.return_value = {"remain_secure": 0}
        trader.passive_order_price.return_value = 1800.0
        trader.market_order_price.return_value = 1800.0
        trader.contract_of.return_value = "VN30F2509"
        bot = DerivativeAutoBot(cfg, strategy=HoldStrategy(), portfolio_risk=risk, trader=trader)
        bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
        bot.tokens.ensure = MagicMock()
        return bot, trader

    def test_live_underfunded_reason(self):
        bot, _ = self._bot()
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            mode="live",
            meta={"snap": bot.trader.snapshot(), "kill_ok": True},
        )
        out = bot._execute_live(intent)
        self.assertTrue(out.get("skipped"))
        self.assertEqual(out.get("reason"), "underfunded")
        self.assertNotEqual(out.get("reason"), "insufficient_margin")

    def test_live_sizes_to_qmax(self):
        bot, trader = self._bot(dynamic=True)
        trader.get_ppse.return_value = {"qmax_buy": 1, "qmax_sell": 0}
        trader.get_balances.return_value = {"remain_secure": 50_000_000}
        trader.place.return_value = {"id": "o1", "orderStatus": "New"}
        trader.wait_order.return_value = {
            "id": "o1",
            "orderStatus": "Filled",
            "filledQuantity": 1,
            "quantity": 1,
        }
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=2,
            price=1800.0,
            mode="live",
            meta={"snap": {"quote": {"bid": 1800, "ask": 1800.1}, "last_price": 1800}, "kill_ok": True},
        )
        out = bot._execute_live(intent)
        self.assertFalse(out.get("skipped"))
        self.assertEqual(out.get("affordability", {}).get("reason"), "sized_to_qmax")
        place_calls = [c for c in trader.place.call_args_list]
        self.assertTrue(place_calls)
        # quantity arg position varies; check kwargs or args
        args, kwargs = place_calls[0]
        qty = kwargs.get("quantity")
        if qty is None and len(args) >= 3:
            qty = args[2]
        self.assertEqual(int(qty), 1)


class TestEvalMetaAffordability(unittest.TestCase):
    def test_eval_puts_afford_on_intent_meta_when_funded(self):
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
                return TradeSignal(action=ACTION_BUY, side="NB", reason="test_buy")

        trader = MagicMock()
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 50_000_000},
            "positions": [],
            "orders": [],
            "ppse": {"qmax_buy": 2, "qmax_sell": 2},
            "quote": {"bid": 1800.0, "ask": 1800.1},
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
        trader.get_position.return_value = None
        trader.get_ppse.return_value = {"qmax_buy": 2, "qmax_sell": 2}
        trader.get_balances.return_value = {"remain_secure": 50_000_000}
        trader.market_order_price.return_value = 1800.0
        trader.place.return_value = {"id": "o1", "orderStatus": "New"}
        trader.wait_order.return_value = {
            "id": "o1",
            "orderStatus": "Filled",
            "filledQuantity": 1,
            "quantity": 1,
        }
        trader.contract_of.return_value = "VN30F2509"

        bot = DerivativeAutoBot(cfg, strategy=BuyOnce(), portfolio_risk=risk, trader=trader)
        bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
        bot.tokens.ensure = MagicMock()
        # Capture intent meta via wrap dispatch
        seen = {}
        orig = bot._dispatch_intent

        def _cap(intent):
            seen["meta"] = dict(intent.meta)
            return orig(intent)

        bot._dispatch_intent = _cap  # type: ignore
        out = bot._evaluate_symbol(cfg.enabled_symbols()[0])
        self.assertIn("affordability", seen.get("meta") or {})
        self.assertTrue((seen["meta"]["affordability"] or {}).get("affordable"))
        self.assertFalse(out.get("execution", {}).get("skipped"))


if __name__ == "__main__":
    unittest.main()
