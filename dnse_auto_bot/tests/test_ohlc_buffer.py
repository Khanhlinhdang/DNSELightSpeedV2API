#!/usr/bin/env python3
"""Unit tests for OHLC WS buffer (seed / upsert / finalize / store aliases)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.bot import DerivativeAutoBot
from dnse_auto_bot.engine.config import EngineConfig
from dnse_auto_bot.engine.ohlc_buffer import OhlcBarSeries, OhlcBufferStore, estimate_max_bars


def _rest_payload(times, closes=None):
    n = len(times)
    closes = closes or [100.0 + i for i in range(n)]
    return {
        "symbol": "VN30F1M",
        "resolution": "5",
        "t": list(times),
        "o": list(closes),
        "h": [c + 1 for c in closes],
        "l": [c - 1 for c in closes],
        "c": list(closes),
        "v": [10.0] * n,
    }


class TestOhlcBarSeries(unittest.TestCase):
    def test_seed_and_upsert_forming_same_t(self):
        ser = OhlcBarSeries(symbol="VN30F1M", resolution="5", max_bars=50)
        ser.seed_from_rest(_rest_payload([100, 200, 300], [1.0, 2.0, 3.0]))
        self.assertTrue(ser.is_ready)
        self.assertEqual(ser.last_bar_time, 300)
        ser.upsert_forming(300, 3.0, 3.5, 2.5, 3.2, 15.0)
        self.assertEqual(len(ser.t), 3)
        self.assertEqual(ser.c[-1], 3.2)
        self.assertEqual(ser.v[-1], 15.0)

    def test_upsert_forming_new_t_appends(self):
        ser = OhlcBarSeries(symbol="VN30F1M", resolution="5", max_bars=50)
        ser.seed_from_rest(_rest_payload([100, 200], [1.0, 2.0]))
        ser.upsert_forming(300, 2.0, 2.5, 1.5, 2.1, 5.0)
        self.assertEqual(ser.t, [100, 200, 300])
        self.assertEqual(ser.c[-1], 2.1)

    def test_finalize_closed_overwrite_and_append(self):
        ser = OhlcBarSeries(symbol="VN30F1M", resolution="5", max_bars=50)
        ser.seed_from_rest(_rest_payload([100], [1.0]))
        ser.finalize_closed(100, 1.0, 1.5, 0.5, 1.2, 9.0)
        self.assertEqual(len(ser.t), 1)
        self.assertEqual(ser.c[0], 1.2)
        ser.finalize_closed(200, 1.2, 2.0, 1.0, 1.8, 11.0)
        self.assertEqual(ser.t, [100, 200])
        self.assertEqual(ser.c[-1], 1.8)

    def test_to_dict_length_and_order(self):
        ser = OhlcBarSeries(symbol="VN30F1M", resolution="5", max_bars=50)
        ser.seed_from_rest(_rest_payload([300, 100, 200], [3.0, 1.0, 2.0]))
        # seed keeps REST order; merge re-sorts
        ser.merge_rest_tail(_rest_payload([150], [1.5]))
        d = ser.to_dict()
        self.assertEqual(d["source"], "ohlc_buffer")
        self.assertEqual(d["t"], sorted(d["t"]))
        self.assertEqual(len(d["t"]), len(d["c"]))
        self.assertEqual(len(d["t"]), 4)

    def test_estimate_max_bars(self):
        self.assertGreaterEqual(estimate_max_bars("5", 5), 100)


class TestOhlcBufferStore(unittest.TestCase):
    def test_alias_contract_to_symbol(self):
        store = OhlcBufferStore(default_lookback_days=5)
        ser = store.get_or_create("VN30F1M", "5")
        ser.seed_from_rest(_rest_payload([100], [1.0]))
        store.register_alias("41I1C000", "VN30F1M", "5")
        store.register_alias("VN30F2506", "VN30F1M", "5")
        hit = store.resolve_series("41I1C000", "5")
        self.assertIs(hit, ser)
        store.apply_ws_ohlc(
            {"symbol": "VN30F2506", "resolution": "5", "time": 200, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 3},
            closed=True,
        )
        self.assertEqual(ser.last_bar_time, 200)
        self.assertEqual(ser.c[-1], 1.5)


class TestGetOhlcForEval(unittest.TestCase):
    def _make_bot(self, *, buffer_on: bool) -> DerivativeAutoBot:
        cfg = EngineConfig.from_dict(
            {
                "mode": "paper",
                "symbols": [{"symbol": "VN30F1M", "resolution": "5"}],
                "strategy": {"name": "hold", "params": {}},
                "ohlc_ws_buffer": buffer_on,
                "ohlc_rest_reconcile_sec": 99999,
                "lookback_days": 5,
            }
        )
        bot = object.__new__(DerivativeAutoBot)
        bot.config = cfg
        bot.ohlc_store = OhlcBufferStore(default_lookback_days=5)
        bot.events = SimpleNamespace(emit=MagicMock())
        bot.trader = MagicMock()
        bot.trader.resolve.side_effect = Exception("no resolve in unit test")
        rest = _rest_payload([100, 200, 300])
        bot.trader.get_ohlc.return_value = dict(rest)
        return bot

    def test_flag_off_always_rest(self):
        bot = self._make_bot(buffer_on=False)
        out = bot._get_ohlc_for_eval("VN30F1M", "5")
        bot.trader.get_ohlc.assert_called_once()
        self.assertNotEqual(out.get("source"), "ohlc_buffer")

    def test_flag_on_ready_skips_rest(self):
        bot = self._make_bot(buffer_on=True)
        ser = bot.ohlc_store.get_or_create("VN30F1M", "5")
        ser.seed_from_rest(_rest_payload([100, 200]))
        ser.last_rest_at = 1e18  # far future → no reconcile
        out = bot._get_ohlc_for_eval("VN30F1M", "5")
        bot.trader.get_ohlc.assert_not_called()
        self.assertEqual(out.get("source"), "ohlc_buffer")
        self.assertEqual(out["t"], [100, 200])

    def test_flag_on_not_ready_seeds_via_rest(self):
        bot = self._make_bot(buffer_on=True)
        out = bot._get_ohlc_for_eval("VN30F1M", "5")
        bot.trader.get_ohlc.assert_called()
        self.assertEqual(out.get("source"), "ohlc_buffer")
        self.assertTrue(bot.ohlc_store.get("VN30F1M", "5").is_ready)


class TestOhlcPersist(unittest.TestCase):
    def test_roundtrip_save_load(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            store = OhlcBufferStore(default_lookback_days=5, persist_dir=Path(td), min_save_interval_sec=0)
            ser = store.get_or_create("VN30F1M", "5")
            ser.seed_from_rest(_rest_payload([100, 200, 300], [1.0, 2.0, 3.0]))
            self.assertTrue(store.save_series(ser, force=True))
            path = Path(td) / "VN30F1M_5.json"
            self.assertTrue(path.exists())
            store2 = OhlcBufferStore(default_lookback_days=5, persist_dir=Path(td))
            loaded = store2.load_series("VN30F1M", "5")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.t, [100, 200, 300])
            self.assertEqual(loaded.c[-1], 3.0)
            self.assertTrue(loaded.stale)

    def test_rest_fail_uses_disk(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            cfg = EngineConfig.from_dict(
                {
                    "mode": "paper",
                    "symbols": [{"symbol": "VN30F1M", "resolution": "5"}],
                    "strategy": {"name": "hold", "params": {}},
                    "ohlc_ws_buffer": True,
                    "ohlc_persist": True,
                    "ohlc_rest_reconcile_sec": 99999,
                    "lookback_days": 5,
                    "runtime_dir": td,
                }
            )
            bot = object.__new__(DerivativeAutoBot)
            bot.config = cfg
            bot.ohlc_store = OhlcBufferStore(
                default_lookback_days=5, persist_dir=Path(td) / "ohlc", min_save_interval_sec=0
            )
            bot.events = SimpleNamespace(emit=MagicMock())
            bot.trader = MagicMock()
            bot.trader.resolve.side_effect = Exception("no resolve")
            ser = bot.ohlc_store.get_or_create("VN30F1M", "5")
            ser.seed_from_rest(_rest_payload([100, 200], [1.0, 2.0]))
            bot.ohlc_store.save_series(ser, force=True)
            bot.ohlc_store = OhlcBufferStore(
                default_lookback_days=5, persist_dir=Path(td) / "ohlc", min_save_interval_sec=0
            )
            bot.ohlc_store.load_series("VN30F1M", "5")
            bot.trader.get_ohlc.side_effect = RuntimeError("rest down")
            out = bot._get_ohlc_for_eval("VN30F1M", "5")
            self.assertEqual(out.get("source"), "ohlc_persist")
            self.assertEqual(out["t"], [100, 200])


if __name__ == "__main__":
    unittest.main()
