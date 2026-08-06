#!/usr/bin/env python3
"""OMS persist / partial / timeout / rate-limit tests."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.oms import OmsStatus, OrderManagementSystem


class TestOmsPersist(unittest.TestCase):
    def test_reload_active_intents(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            oms = OrderManagementSystem(
                base / "oms.jsonl",
                active_path=base / "oms_active.json",
                min_place_interval_sec=0,
            )
            intent = oms.create(
                symbol="VN30F1M", side="NB", quantity=1, price=1900.0, mode="live"
            )
            intent.status = OmsStatus.ACK.value
            intent.order_id = "42"
            oms._persist(intent)

            oms2 = OrderManagementSystem(
                base / "oms.jsonl",
                active_path=base / "oms_active.json",
                min_place_interval_sec=0,
            )
            self.assertIn(intent.id, oms2.intents)
            self.assertEqual(oms2.intents[intent.id].order_id, "42")
            self.assertEqual(len(oms2.open_intents()), 1)

    def test_client_order_id_passed(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")
            seen = {}

            def place(side, price, qty, **kw):
                seen.update(kw)
                return {"order_id": "9", "status": "New"}

            oms.execute_live(
                intent,
                place=place,
                wait=lambda *a, **k: {"orderStatus": "Filled"},
                cancel=lambda *a, **k: {},
            )
            self.assertEqual(seen.get("client_order_id"), intent.id)

    def test_partial_chase_then_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(
                symbol="VN30F1M",
                side="NB",
                quantity=2,
                price=1900.0,
                mode="live",
                chase_ticks=1,
            )
            calls = {"modify": 0, "cancel": 0, "waits": 0}

            def place(*a, **k):
                return {"order_id": "1", "status": "New"}

            def wait(oid, timeout=1):
                calls["waits"] += 1
                if calls["waits"] == 1:
                    return {
                        "orderStatus": "PartiallyFilled",
                        "filledQuantity": 1,
                        "quantity": 2,
                    }
                return {
                    "orderStatus": "PartiallyFilled",
                    "filledQuantity": 1,
                    "quantity": 2,
                }

            def modify(oid, price=None):
                calls["modify"] += 1

            def cancel(oid):
                calls["cancel"] += 1

            out = oms.execute_live(
                intent, place=place, wait=wait, cancel=cancel, modify=modify, tick_size=0.1
            )
            self.assertEqual(calls["modify"], 1)
            self.assertEqual(calls["cancel"], 1)
            self.assertEqual(out["oms_status"], OmsStatus.CANCELLED.value)
            self.assertEqual(intent.filled_qty, 1)

    def test_timeout_cancels(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(Path(td) / "oms.jsonl", min_place_interval_sec=0)
            intent = oms.create(
                symbol="VN30F1M", side="NB", quantity=1, price=1900.0, mode="live"
            )
            cancelled = []

            def place(*a, **k):
                return {"order_id": "7", "status": "New"}

            def wait(oid, timeout=1):
                return {"orderStatus": "Pending"}

            out = oms.execute_live(
                intent,
                place=place,
                wait=wait,
                cancel=lambda oid: cancelled.append(oid),
            )
            self.assertEqual(out["oms_status"], OmsStatus.TIMEOUT.value)
            self.assertEqual(cancelled, ["7"])
            self.assertEqual(oms.timeouts, 1)

    def test_rate_limit_reject(self):
        with tempfile.TemporaryDirectory() as td:
            oms = OrderManagementSystem(
                Path(td) / "oms.jsonl",
                min_place_interval_sec=0,
                max_places_per_hour=1,
            )
            a = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")
            b = oms.create(symbol="VN30F1M", side="NB", quantity=1, price=1.0, mode="live")

            def place(*a, **k):
                return {"order_id": "1", "status": "New"}

            oms.execute_live(
                a,
                place=place,
                wait=lambda *a, **k: {"orderStatus": "Filled"},
                cancel=lambda *a, **k: {},
            )
            out = oms.execute_live(
                b,
                place=place,
                wait=lambda *a, **k: {"orderStatus": "Filled"},
                cancel=lambda *a, **k: {},
            )
            self.assertTrue(out.get("skipped"))
            self.assertIn("max_places_per_hour", out.get("reason", ""))
            self.assertEqual(b.status, OmsStatus.REJECTED.value)


if __name__ == "__main__":
    unittest.main()
