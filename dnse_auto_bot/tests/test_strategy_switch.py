#!/usr/bin/env python3
"""StrategySwitcher, SWITCH file, config hash, evaluate isolation."""
from __future__ import annotations

import json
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
from dnse_auto_bot.engine.market_gates import MarketGateConfig
from dnse_auto_bot.engine.paper_broker import PaperPosition
from dnse_auto_bot.engine.strategy_switch import process_switch_file
from dnse_auto_bot.risk import PortfolioRiskConfig, RiskProfile
from dnse_auto_bot.strategy import HoldStrategy, TradeSignal


def _paper_bot(*, td: str, strategy: str = "ema"):
    cfg = EngineConfig.of(
        mode="paper",
        obtain_token=False,
        enable_websocket=False,
        use_instance_lock=False,
        wait_for_session=False,
        require_session=False,
        require_tradable=False,
        strategy={"name": strategy, "params": {"fast": 3, "slow": 5} if strategy == "ema" else {}},
        symbols=["VN30F1M"],
        runtime_dir=td,
        min_strategy_bars=0,
        closed_bar_only=False,
    )
    trader = MagicMock()
    trader.client.ws = None
    bot = DerivativeAutoBot(cfg, trader=trader)
    bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
    return bot


class TestStrategySwitch(unittest.TestCase):
    def test_queued_when_position(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            bot = _paper_bot(td=td)
            bot.paper.positions["VN30F1M"] = PaperPosition(
                symbol="VN30F1M", side="LONG", quantity=1, avg_price=1800.0
            )
            prev = bot.strategy.name
            out = bot.switch_strategy("hold")
            self.assertTrue(out.get("queued"))
            self.assertFalse(out.get("applied"))
            self.assertEqual(bot.strategy.name, prev)
            bot.events.close()

    def test_flat_ema_to_hold(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            bot = _paper_bot(td=td, strategy="ema")
            out = bot.switch_strategy("hold")
            self.assertTrue(out.get("applied"))
            self.assertEqual(bot.strategy.name, "hold")
            self.assertEqual(bot._strategy_name, "hold")
            bot.events.close()

    def test_unknown_name_unchanged(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            bot = _paper_bot(td=td, strategy="hold")
            out = bot.switch_strategy("not_a_real_strategy")
            self.assertFalse(out.get("ok"))
            self.assertEqual(out.get("reason"), "unknown_strategy")
            self.assertEqual(bot.strategy.name, "hold")
            bot.events.close()

    def test_switch_file_heartbeat(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            bot = _paper_bot(td=td, strategy="ema")
            path = Path(td) / "SWITCH"
            path.write_text(json.dumps({"name": "hold", "params": {}}), encoding="utf-8")
            result = process_switch_file(bot)
            self.assertTrue(result and result.applied)
            self.assertEqual(bot.strategy.name, "hold")
            self.assertFalse(path.exists())
            bot.events.close()


class TestConfigHashAndIsolate(unittest.TestCase):
    def test_hash_stable(self):
        a = EngineConfig.of(mode="paper", symbols=["VN30F1M"], strategy={"name": "ema", "params": {}})
        b = EngineConfig.of(mode="paper", symbols=["VN30F1M"], strategy={"name": "ema", "params": {}})
        self.assertEqual(a.config_hash(), b.config_hash())
        c = EngineConfig.of(mode="paper", symbols=["VN30F1M"], strategy={"name": "hold", "params": {}})
        self.assertNotEqual(a.config_hash(), c.config_hash())

    def test_strategy_exception_isolates_symbol(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = EngineConfig.of(
                mode="paper",
                obtain_token=False,
                enable_websocket=False,
                use_instance_lock=False,
                wait_for_session=False,
                require_session=False,
                require_tradable=False,
                strategy={"name": "hold", "params": {}},
                symbols=["VN30F1M", "VN30F2M"],
                runtime_dir=td,
                min_strategy_bars=0,
                closed_bar_only=False,
            )
            risk = PortfolioRiskConfig.from_profile(RiskProfile.BALANCED, closed_bar_only=False)

            class BoomHold(HoldStrategy):
                def evaluate(self, ctx):
                    if ctx.symbol == "VN30F1M":
                        raise RuntimeError("typo")
                    return TradeSignal.hold("ok_other")

            trader = MagicMock()
            trader.client.ws = None
            trader.snapshot.return_value = {
                "balances": {"remain_secure": 50_000_000},
                "positions": [],
                "orders": [],
                "ppse": {"qmax_buy": 2},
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
            bot = DerivativeAutoBot(cfg, strategy=BoomHold(), portfolio_risk=risk, trader=trader)
            bot.gate_cfg = MarketGateConfig(require_session=False, require_tradable=False)
            specs = cfg.enabled_symbols()
            a = bot._evaluate_symbol(specs[0])
            b = bot._evaluate_symbol(specs[1])
            self.assertIn("strategy_error", (a.get("signal") or {}).get("reason") or "")
            self.assertEqual((b.get("signal") or {}).get("reason"), "ok_other")
            self.assertGreaterEqual(bot.metrics.errors, 1)
            bot.events.close()


if __name__ == "__main__":
    unittest.main()
