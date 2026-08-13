#!/usr/bin/env python3
"""Strategy package layout — SMC folder + shims + template isolation."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.registry import available, clear, create, discover_builtin
from dnse_auto_bot.strategy import Strategy, StrategyContext, TradeSignal


class TestStrategyPackages(unittest.TestCase):
    def setUp(self) -> None:
        clear()
        discover_builtin()

    def test_registry_smc_lq_ob(self):
        strat = create("smc_lq_ob", {})
        self.assertIsInstance(strat, Strategy)
        self.assertEqual(getattr(strat, "name", ""), "smc_lq_ob")

    def test_registry_smc_alias(self):
        strat = create("smc", {})
        self.assertIsInstance(strat, Strategy)

    def test_registry_ema_unchanged(self):
        strat = create("ema", {"fast": 9, "slow": 21})
        self.assertIsInstance(strat, Strategy)

    def test_legacy_import_smc_lq_ob(self):
        import dnse_auto_bot.strategies.smc_lq_ob as mod

        self.assertTrue(hasattr(mod, "SmcLqObStrategy"))
        self.assertTrue(hasattr(mod, "DEFAULT_SMC_PARAMS"))
        self.assertTrue(hasattr(mod, "build_smc_frame"))

    def test_legacy_import_joshua_shim(self):
        import dnse_auto_bot.strategies._smc_joshua as josh

        self.assertTrue(hasattr(josh, "smc"))

    def test_canonical_package_import(self):
        import dnse_auto_bot.strategies.smc.strategy as strat_mod

        self.assertTrue(hasattr(strat_mod, "SmcLqObStrategy"))
        from dnse_auto_bot.strategies import smc as pkg

        self.assertTrue(hasattr(pkg, "SmcLqObStrategy"))

    def test_discover_lists_smc(self):
        clear()
        discover_builtin()
        names = available()
        self.assertIn("smc_lq_ob", names)
        self.assertIn("smc", names)
        self.assertIn("ema", names)

    def test_template_not_registered(self):
        clear()
        discover_builtin()
        self.assertNotIn("my_strategy", available())

    def test_smc_evaluate_smoke(self):
        strat = create("smc_lq_ob", {"min_bars": 5})
        n = 100
        closes = [1800.0 + (i % 7) * 0.2 for i in range(n)]
        ctx = StrategyContext(
            symbol="VN30F1M",
            contract="VN30F1M",
            trading="VN30F1M",
            resolution="5",
            ohlc={
                "t": list(range(n)),
                "o": closes,
                "h": [c + 1.0 for c in closes],
                "l": [c - 1.0 for c in closes],
                "c": closes,
                "v": [1] * n,
            },
            last_price=closes[-1],
            bar_index=n - 1,
            bar_time=n - 1,
            positions=[],
        )
        sig = strat.evaluate(ctx)
        self.assertIsInstance(sig, TradeSignal)


if __name__ == "__main__":
    unittest.main()
