#!/usr/bin/env python3
"""RiskGateway ordered blockers — eval and live share reason codes."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.affordability import AffordabilitySnapshot
from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.market_gates import GateDecision, MarketGateConfig
from dnse_auto_bot.engine.risk_gateway import evaluate_entry
from dnse_auto_bot.risk import PortfolioRiskConfig, RiskDecision, RiskProfile
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


def _aff(*, ok: bool) -> AffordabilitySnapshot:
    return AffordabilitySnapshot(
        symbol="VN30F1M",
        side="NB",
        want_qty=1,
        qmax=1 if ok else 0,
        remain_secure=50_000_000 if ok else 0,
        affordable=ok,
        effective_qty=1 if ok else 0,
        reason="ok" if ok else "underfunded",
    )


class TestGatewayOrder(unittest.TestCase):
    def test_circuit_before_afford(self):
        d = evaluate_entry(circuit_paused=True, afford=_aff(ok=False), want_qty=1)
        self.assertFalse(d.ok)
        self.assertEqual(d.reason, "circuit_open")
        self.assertEqual(d.stage, "circuit")

    def test_kill_before_pretrade(self):
        d = evaluate_entry(
            kill=RiskDecision(False, "kill_block"),
            pretrade=RiskDecision(False, "quantity<=0"),
            afford=_aff(ok=True),
        )
        self.assertEqual(d.reason, "kill_block")
        self.assertEqual(d.stage, "kill")

    def test_remote_kill_before_circuit(self):
        d = evaluate_entry(remote_kill=True, circuit_paused=True)
        self.assertEqual(d.reason, "remote_kill")

    def test_session_not_ready_before_gates(self):
        d = evaluate_entry(
            session_ready=False,
            gate=GateDecision(False, "symbol_not_tradable"),
        )
        self.assertEqual(d.reason, "session_not_ready")

    def test_session_closed(self):
        d = evaluate_entry(wait_for_session=True, market_open=False)
        self.assertEqual(d.reason, "session_closed")


class TestEvalLiveSameReason(unittest.TestCase):
    def _bot(self):
        td = tempfile.mkdtemp()
        cfg = EngineConfig.of(
            mode="live",
            obtain_token=False,
            enable_websocket=False,
            use_instance_lock=False,
            wait_for_session=False,
            arm_when_funded=True,
            require_tradable=False,
            require_session=False,
            strategy={"name": "hold", "params": {}},
            symbols=["VN30F1M"],
            min_strategy_bars=0,
            closed_bar_only=False,
            runtime_dir=td,
        )
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile.CONSERVATIVE,
            require_affordable=True,
            default_quantity=1,
            closed_bar_only=False,
        )
        trader = MagicMock()
        trader.snapshot.return_value = {
            "balances": {"remain_secure": 0},
            "positions": [],
            "orders": [],
            "ppse": {"qmax_buy": 0, "qmax_sell": 0},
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
        trader.get_ppse.return_value = {"qmax_buy": 0, "qmax_sell": 0}
        trader.get_balances.return_value = {"remain_secure": 0}
        trader.market_order_price.return_value = 1800.0
        trader.contract_of.return_value = "VN30F2509"

        class BuyOnce(HoldStrategy):
            def evaluate(self, ctx):
                return TradeSignal(action=ACTION_BUY, side="NB", reason="test_buy")

        bot = DerivativeAutoBot(cfg, strategy=BuyOnce(), portfolio_risk=risk, trader=trader)
        bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
        bot.tokens.ensure = MagicMock()
        return bot

    def test_underfunded_eval_and_live(self):
        bot = self._bot()
        eval_out = bot._evaluate_symbol(bot.config.enabled_symbols()[0])
        self.assertTrue(eval_out.get("execution", {}).get("skipped"))
        self.assertEqual(eval_out.get("execution", {}).get("reason"), "underfunded")
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            mode="live",
            meta={"snap": bot.trader.snapshot(), "kill_ok": True},
        )
        live_out = bot._execute_live(intent)
        self.assertTrue(live_out.get("skipped"))
        self.assertEqual(live_out.get("reason"), "underfunded")
        self.assertEqual(eval_out["execution"]["reason"], live_out["reason"])

    def test_circuit_eval_and_dispatch(self):
        bot = self._bot()
        bot.reconcile_breaker.failures = 9
        bot.reconcile_breaker.opened_at = 1e12
        bot._trading_paused = True
        eval_out = bot._evaluate_symbol(bot.config.enabled_symbols()[0])
        self.assertEqual(eval_out.get("execution", {}).get("reason"), "circuit_open")
        intent = OrderIntent(
            symbol="VN30F1M",
            signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
            quantity=1,
            mode="live",
            meta={"snap": bot.trader.snapshot(), "kill_ok": True},
        )
        disp = bot._dispatch_intent(intent)
        self.assertEqual(disp.get("reason"), "circuit_open")


if __name__ == "__main__":
    unittest.main()
