#!/usr/bin/env python3
"""Unit tests for config, registry, paper broker, backtest parity."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.engine.config import EngineConfig, load_config
from dnse_auto_bot.engine.paper_broker import PaperBroker
from dnse_auto_bot.engine.registry import available, clear, create, register
from dnse_auto_bot.strategy import (
    ACTION_BUY,
    ACTION_HOLD,
    ACTION_SELL,
    EmaStrategy,
    HoldStrategy,
    TradeSignal,
)


class TestConfig(unittest.TestCase):
    def test_from_dict_legacy_symbol(self):
        cfg = EngineConfig.from_dict(
            {"symbol": "VN30F1M", "resolution": "15", "mode": "paper", "strategy": "ema"}
        )
        self.assertEqual(cfg.symbol, "VN30F1M")
        self.assertEqual(cfg.resolution, "15")
        self.assertEqual(cfg.strategy.name, "ema")
        self.assertEqual(cfg.mode, "paper")

    def test_multi_symbol(self):
        cfg = EngineConfig.from_dict(
            {
                "symbols": [
                    {"symbol": "VN30F1M", "resolution": "5"},
                    {"symbol": "VN30F2M", "resolution": "15", "enabled": False},
                ]
            }
        )
        self.assertEqual([s.symbol for s in cfg.enabled_symbols()], ["VN30F1M"])
        self.assertEqual(cfg.primary_symbol, "VN30F1M")

    def test_load_default_json(self):
        cfg = load_config(apply_env=False)
        self.assertGreaterEqual(len(cfg.symbols), 1)
        self.assertEqual(cfg.strategy.name, "ema")

    def test_load_overrides_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cfg.json"
            path.write_text(
                json.dumps(
                    {
                        "mode": "smoke",
                        "symbols": ["VN30F1M"],
                        "strategy": {"name": "hold", "params": {}},
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_config(path, apply_env=False)
            self.assertEqual(cfg.mode, "smoke")
            self.assertEqual(cfg.strategy.name, "hold")

    def test_unknown_keys_warn(self):
        import logging

        with self.assertLogs("dnse_auto_bot.engine.config", level="WARNING") as cm:
            cfg = EngineConfig.from_dict(
                {"mode": "paper", "symbols": ["VN30F1M"], "typo_poll_secnds": 5}
            )
        self.assertEqual(cfg.mode, "paper")
        self.assertTrue(any("typo_poll_secnds" in x for x in cm.output))

    def test_strict_config_raises(self):
        with self.assertRaises(ValueError):
            EngineConfig.from_dict(
                {
                    "mode": "paper",
                    "symbols": ["VN30F1M"],
                    "strict_config": True,
                    "not_a_real_key": 1,
                }
            )


class TestRegistry(unittest.TestCase):
    def setUp(self):
        clear()

    def tearDown(self):
        clear()

    def test_register_and_create(self):
        @register("unit_hold")
        def _build(**params):
            return HoldStrategy()

        strat = create("unit_hold")
        self.assertIsInstance(strat, HoldStrategy)
        self.assertIn("unit_hold", available())

    def test_builtin_ema(self):
        clear()
        strat = create("ema", {"fast": 3, "slow": 5})
        self.assertIsInstance(strat, EmaStrategy)
        self.assertEqual(strat.fast, 3)
        self.assertEqual(strat.slow, 5)


class TestPaperAndBacktest(unittest.TestCase):
    def test_paper_roundtrip(self):
        broker = PaperBroker(slippage_ticks=1)
        buy = TradeSignal(action=ACTION_BUY, reason="t")
        r1 = broker.execute(symbol="VN30F1M", signal=buy, price=1800.0, quantity=1)
        self.assertFalse(r1.get("skipped"))
        self.assertEqual(broker.positions["VN30F1M"].side, "LONG")
        self.assertEqual(r1["fill"]["price"], 1800.1)

        close = TradeSignal(action="CLOSE", reason="exit")
        r2 = broker.execute(symbol="VN30F1M", signal=close, price=1810.0, quantity=1)
        self.assertIn("closed", r2)
        self.assertNotIn("VN30F1M", broker.positions)

    def test_backtest_parity_uses_same_strategy(self):
        closes = [100 + i * 0.5 for i in range(40)] + [120 - i * 0.5 for i in range(40)]
        ohlc = {
            "t": list(range(len(closes))),
            "o": closes,
            "h": [c + 0.2 for c in closes],
            "l": [c - 0.2 for c in closes],
            "c": closes,
            "v": [1] * len(closes),
        }
        result = run_backtest(
            EmaStrategy(fast=3, slow=8),
            symbol="VN30F1M",
            contract="TEST",
            ohlc=ohlc,
            quantity=1,
            closed_bar_only=True,
        )
        self.assertEqual(result.bars, len(closes))
        self.assertIsInstance(result.signals, int)
        self.assertEqual(result.fills, len(result.trades))

    def test_signal_side_mapping(self):
        buy = TradeSignal(action=ACTION_BUY)
        sell = TradeSignal(action=ACTION_SELL)
        self.assertEqual(buy.side, "NB")
        self.assertEqual(sell.side, "NS")
        self.assertTrue(buy.is_entry)
        self.assertTrue(sell.is_entry)
        hold = TradeSignal(action=ACTION_HOLD)
        self.assertTrue(hold.is_flat)


if __name__ == "__main__":
    unittest.main()
