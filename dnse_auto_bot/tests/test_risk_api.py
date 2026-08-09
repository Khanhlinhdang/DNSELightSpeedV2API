#!/usr/bin/env python3
"""validate_risk_overrides tests."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.risk_api import build_portfolio_risk, validate_risk_overrides


class TestRiskApi(unittest.TestCase):
    def test_unknown_key(self):
        clean, unknown = validate_risk_overrides(
            {"max_quantity_per_order": 2, "max_drawwdown_pct": 0.1}
        )
        self.assertEqual(clean.get("max_quantity_per_order"), 2)
        self.assertIn("max_drawwdown_pct", unknown)

    def test_strict_raises(self):
        with self.assertRaises(ValueError):
            validate_risk_overrides({"typo_key": 1}, strict=True)

    def test_build_applies_known(self):
        cfg, mgr, unknown = build_portfolio_risk(
            "balanced", {"default_quantity": 3, "bogus": 1}
        )
        self.assertEqual(cfg.default_quantity, 3)
        self.assertIn("bogus", unknown)
        self.assertIsNotNone(mgr)


if __name__ == "__main__":
    unittest.main()
