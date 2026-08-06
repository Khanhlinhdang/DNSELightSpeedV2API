#!/usr/bin/env python3
"""BotState migration + position bracket key tests."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.position_risk import PositionRiskEngine, bracket_key
from dnse_auto_bot.runtime_helpers import BotState, BotStateStore, migrate_bot_state
from dnse_auto_bot.strategy import TradeSignal, ACTION_BUY


class TestStateMigrate(unittest.TestCase):
    def test_v0_flat_brackets(self):
        raw = {
            "day_key": "2026-01-01",
            "position_risk": {
                "VN30F1M": {
                    "symbol": "VN30F1M",
                    "side": "LONG",
                    "quantity": 1,
                    "entry_price": 1800.0,
                }
            },
        }
        migrated = migrate_bot_state(raw)
        self.assertEqual(migrated["state_version"], 1)
        self.assertIn("brackets", migrated["position_risk"])
        st = BotState.from_dict(raw)
        self.assertEqual(st.state_version, 1)
        self.assertIn("brackets", st.position_risk)

    def test_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state.json"
            path.write_text(json.dumps({"last_bar_time": 123}), encoding="utf-8")
            store = BotStateStore(path)
            self.assertEqual(store.state.state_version, 1)
            self.assertEqual(store.state.last_bar_time, 123)
            store.save()
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["state_version"], 1)


class TestBracketKey(unittest.TestCase):
    def test_prefer_trading(self):
        self.assertEqual(bracket_key("VN30F1M", contract="C1", trading="VN30F1M"), "VN30F1M")
        self.assertEqual(bracket_key("alias", contract="VN30F2509"), "VN30F2509")

    def test_independent_keys(self):
        eng = PositionRiskEngine()
        sig = TradeSignal(action=ACTION_BUY, stop_loss=1.0, take_profit=2.0)
        eng.register_from_signal(
            symbol="A", side="NB", quantity=1, entry_price=10, signal=sig, trading="T1"
        )
        eng.register_from_signal(
            symbol="B", side="NB", quantity=1, entry_price=20, signal=sig, trading="T2"
        )
        self.assertEqual(len(eng.brackets), 2)
        self.assertIsNotNone(eng.get("A", trading="T1"))
        self.assertIsNotNone(eng.get("B", trading="T2"))


if __name__ == "__main__":
    unittest.main()
