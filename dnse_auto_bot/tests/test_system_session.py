#!/usr/bin/env python3
"""End-to-end mock session: restore → risk → switch → kill persist."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.execution import OrderIntent
from dnse_auto_bot.engine.market_gates import MarketGateConfig
from dnse_auto_bot.engine.paper_broker import PaperPosition
from dnse_auto_bot.engine.session_watch import SessionStatus
from dnse_auto_bot.risk import PortfolioRiskConfig, RiskProfile
from dnse_auto_bot.strategy import ACTION_BUY, HoldStrategy, TradeSignal


def _resolved():
    r = MagicMock()
    r.contract = "VN30F2509"
    r.trading = "VN30F1M"
    r.to_dict.return_value = {"contract": "VN30F2509", "trading": "VN30F1M"}
    return r


def _trader(*, remain=0, qmax=0):
    t = MagicMock()
    t.client.ws = None
    t.resolve.return_value = _resolved()
    t.snapshot.return_value = {
        "balances": {"remain_secure": remain},
        "positions": [],
        "orders": [],
        "ppse": {"qmax_buy": qmax, "qmax_sell": qmax},
        "quote": {"bid": 1800.0, "ask": 1800.1},
        "session": {},
        "last_price": 1800.0,
        "trade": {},
    }
    t.get_positions.return_value = []
    t.get_orders.return_value = []
    t.get_balances.return_value = {"remain_secure": remain}
    t.list_instruments.return_value = []
    t.is_tradable.return_value = True
    t.get_ohlc.return_value = {
        "t": [1, 2, 3],
        "o": [1, 1, 1],
        "h": [1, 1, 1],
        "l": [1, 1, 1],
        "c": [1800.0, 1801.0, 1802.0],
    }
    t.get_position.return_value = None
    t.get_ppse.return_value = {"qmax_buy": qmax, "qmax_sell": qmax}
    t.market_order_price.return_value = 1800.0
    t.passive_order_price.return_value = 1800.0
    t.contract_of.return_value = "VN30F2509"
    t.trading_of.return_value = "VN30F1M"
    t.get_last_price.return_value = 1800.0
    return t


class BuyOnce(HoldStrategy):
    def evaluate(self, ctx):
        return TradeSignal(action=ACTION_BUY, side="NB", reason="test_buy")


class TestSystemSession(unittest.TestCase):
    def test_restore_eval_circuit_session_switch_kill(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = EngineConfig.of(
                mode="live",
                obtain_token=False,
                enable_websocket=False,
                use_instance_lock=False,
                wait_for_session=True,
                arm_when_funded=True,
                flatten_on_kill=True,
                use_exchange_tp_sl=False,
                require_session=False,
                require_tradable=False,
                strategy={"name": "ema", "params": {"fast": 3, "slow": 5}},
                symbols=["VN30F1M"],
                runtime_dir=td,
                min_strategy_bars=0,
                closed_bar_only=False,
                reconcile_fail_threshold=2,
                reconcile_pause_sec=60,
            )
            risk = PortfolioRiskConfig.from_profile(
                RiskProfile.CONSERVATIVE,
                require_affordable=True,
                default_quantity=1,
                closed_bar_only=False,
            )
            trader = _trader(remain=0, qmax=0)
            bot = DerivativeAutoBot(cfg, strategy=BuyOnce(), portfolio_risk=risk, trader=trader)
            bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
            bot.tokens.ensure = MagicMock()

            restore = bot.restore_session()
            self.assertTrue(restore.get("session_ready"))

            eval_out = bot._evaluate_symbol(cfg.enabled_symbols()[0])
            self.assertTrue(eval_out.get("execution", {}).get("skipped"))
            self.assertEqual(eval_out.get("execution", {}).get("reason"), "underfunded")

            bot.reconcile_breaker.failures = 2
            bot.reconcile_breaker.opened_at = time.time()
            bot._trading_paused = True
            intent = OrderIntent(
                symbol="VN30F1M",
                signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
                quantity=1,
                mode="live",
                meta={"snap": trader.snapshot(), "kill_ok": True},
            )
            circ = bot._dispatch_intent(intent)
            self.assertEqual(circ.get("reason"), "circuit_open")
            bot.reconcile_breaker.failures = 0
            bot.reconcile_breaker.opened_at = 0.0
            bot._trading_paused = False

            bot.config.mode = "paper"
            status = SessionStatus(is_open=False, phase="closed", reason="night", next_poll_seconds=60)
            bot._apply_session_status(status)
            self.assertFalse(bot._market_open)
            closed = bot._evaluate_symbol(cfg.enabled_symbols()[0])
            self.assertEqual(closed.get("execution", {}).get("reason"), "session_closed")
            bot._apply_session_status(
                SessionStatus(is_open=True, phase="continuous", reason="ok", next_poll_seconds=60)
            )

            bot.paper.positions["VN30F1M"] = PaperPosition(
                symbol="VN30F1M", side="LONG", quantity=1, avg_price=1800.0
            )
            blocked = bot.switch_strategy("hold")
            self.assertTrue(blocked.get("queued"))
            self.assertEqual(bot._strategy_name, "ema")
            bot.paper.positions.clear()
            ok = bot.switch_strategy("hold")
            self.assertTrue(ok.get("applied"))
            self.assertEqual(bot.strategy.name, "hold")

            seen = {}

            def _cap(event, **payload):
                if event == "exec_result":
                    seen.update(payload)

            bot.events.emit = _cap  # type: ignore
            bot.config.mode = "paper"
            bot.paper.session_ok = True
            fill_intent = OrderIntent(
                symbol="VN30F1M",
                signal=TradeSignal(action=ACTION_BUY, side="NB", reason="t"),
                quantity=1,
                price=1800.0,
                mode="paper",
                meta={"snap": {"last_price": 1800.0}},
            )
            result = bot._execute_intent_sync(fill_intent)
            bot._on_exec_result(fill_intent, result)
            self.assertEqual(seen.get("correlation_id"), fill_intent.correlation_id)

            (Path(td) / "KILL").write_text("1", encoding="utf-8")
            bot._apply_remote_kill()
            bot._shutdown_sync()
            state_path = Path(td) / "state.json"
            self.assertTrue(state_path.exists())
            json.loads(state_path.read_text(encoding="utf-8"))
            try:
                bot.events.close()
            except Exception:
                pass

    def test_smoke_registry(self):
        from dnse_auto_bot.engine.registry import create

        self.assertEqual(create("hold").name, "hold")
        ema = create("ema", {"fast": 3, "slow": 8})
        self.assertTrue(ema.name)
        smc = create("smc_lq_ob")
        self.assertTrue(getattr(smc, "name", None))


if __name__ == "__main__":
    unittest.main()
