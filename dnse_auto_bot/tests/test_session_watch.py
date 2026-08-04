#!/usr/bin/env python3
"""Unit tests for SessionWatcher / clock schedule / closed session ids."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.market_gates import check_session
from dnse_auto_bot.engine.session_watch import (
    VN_TZ,
    DEFAULT_STOCK_WINDOWS,
    SessionWatchConfig,
    SessionWatcher,
    clock_phase,
    resolve_windows,
    session_id_is_closed,
)


class TestClockPhase(unittest.TestCase):
    def test_morning_open(self):
        now = datetime(2026, 8, 4, 10, 0, tzinfo=VN_TZ)  # Tuesday
        phase, _ = clock_phase(now)
        self.assertEqual(phase, "open")

    def test_lunch(self):
        now = datetime(2026, 8, 4, 12, 0, tzinfo=VN_TZ)
        phase, _ = clock_phase(now)
        self.assertEqual(phase, "lunch")

    def test_night_open(self):
        now = datetime(2026, 8, 4, 20, 0, tzinfo=VN_TZ)
        phase, _ = clock_phase(now, include_night=True)
        self.assertEqual(phase, "open")

    def test_night_disabled(self):
        now = datetime(2026, 8, 4, 20, 0, tzinfo=VN_TZ)
        phase, _ = clock_phase(now, include_night=False)
        self.assertEqual(phase, "closed")

    def test_after_hours(self):
        now = datetime(2026, 8, 4, 16, 0, tzinfo=VN_TZ)
        phase, _ = clock_phase(now)
        self.assertEqual(phase, "closed")

    def test_stock_preopen_closed(self):
        now = datetime(2026, 8, 5, 8, 50, tzinfo=VN_TZ)
        phase, _ = clock_phase(now, product_group="STX")
        self.assertEqual(phase, "closed")

    def test_stock_morning_open(self):
        now = datetime(2026, 8, 5, 9, 30, tzinfo=VN_TZ)
        phase, _ = clock_phase(now, product_group="STX")
        self.assertEqual(phase, "open")

    def test_stock_no_night(self):
        now = datetime(2026, 8, 5, 20, 0, tzinfo=VN_TZ)
        phase, _ = clock_phase(now, product_group="STX", include_night=True)
        self.assertEqual(phase, "closed")

    def test_resolve_windows_stock(self):
        self.assertEqual(resolve_windows("STX"), DEFAULT_STOCK_WINDOWS)
        self.assertEqual(resolve_windows("STO"), DEFAULT_STOCK_WINDOWS)


class TestSessionId(unittest.TestCase):
    def test_closed_ids(self):
        self.assertTrue(session_id_is_closed("99"))
        self.assertTrue(session_id_is_closed(90))
        self.assertFalse(session_id_is_closed("30"))
        self.assertFalse(session_id_is_closed(None))


class TestMarketGateSession(unittest.TestCase):
    def test_blocks_session_99(self):
        g = check_session({"session_id": "99", "event_id": "AB2"}, require_session=True)
        self.assertFalse(g.ok)
        self.assertIn("closed", g.reason)

    def test_allows_active_sid(self):
        g = check_session({"session_id": "30", "event_id": "AA1"}, require_session=True)
        self.assertTrue(g.ok)

    def test_blocks_api_error(self):
        g = check_session({"error": "http_429", "http_status": 429}, require_session=True)
        self.assertFalse(g.ok)


class TestSessionWatcher(unittest.TestCase):
    def test_weekend_no_api_needed(self):
        calls = {"n": 0}

        def fetch_session():
            calls["n"] += 1
            return {"session_id": "30", "event_id": "X"}

        def fetch_dates():
            return ["2026-08-03", "2026-08-04"]  # Mon/Tue — Sat not listed

        w = SessionWatcher(
            fetch_session,
            fetch_dates,
            SessionWatchConfig(min_api_interval_sec=0, poll_weekend_sec=100),
        )
        sat = datetime(2026, 8, 8, 10, 0, tzinfo=VN_TZ)  # Saturday
        st = w.poll(now=sat, force_api=False)
        self.assertFalse(st.is_open)
        self.assertEqual(st.phase, "weekend")
        self.assertGreaterEqual(st.next_poll_seconds, 100)

    def test_holiday_from_calendar(self):
        w = SessionWatcher(
            lambda: {"session_id": "30"},
            lambda: ["2026-08-03", "2026-08-04"],
            SessionWatchConfig(min_api_interval_sec=0),
        )
        # Wednesday not in working dates
        wed = datetime(2026, 8, 5, 10, 0, tzinfo=VN_TZ)
        st = w.poll(now=wed)
        self.assertFalse(st.is_open)
        self.assertEqual(st.phase, "holiday")

    def test_api_closed_overrides_clock_open(self):
        w = SessionWatcher(
            lambda: {"session_id": "99", "event_id": "AB2"},
            lambda: ["2026-08-04"],
            SessionWatchConfig(min_api_interval_sec=0),
        )
        tue = datetime(2026, 8, 4, 10, 0, tzinfo=VN_TZ)
        st = w.poll(now=tue, force_api=True)
        self.assertFalse(st.is_open)
        self.assertIn("closed", st.reason)

    def test_api_error_never_raises(self):
        def boom():
            raise RuntimeError("network down")

        w = SessionWatcher(
            boom,
            lambda: ["2026-08-04"],
            SessionWatchConfig(min_api_interval_sec=0, trust_clock_on_api_error=True),
        )
        tue = datetime(2026, 8, 4, 10, 0, tzinfo=VN_TZ)
        st = w.poll(now=tue, force_api=True)
        self.assertTrue(st.is_open)  # clock says open
        self.assertIn("api_error", st.reason)

    def test_rate_limit_backoff(self):
        n = {"i": 0}

        def flaky():
            n["i"] += 1
            return {"error": "http_429", "http_status": 429}

        w = SessionWatcher(
            flaky,
            lambda: ["2026-08-04"],
            SessionWatchConfig(min_api_interval_sec=0, max_backoff_sec=600),
        )
        tue = datetime(2026, 8, 4, 16, 0, tzinfo=VN_TZ)  # closed by clock
        st1 = w.poll(now=tue, force_api=True)
        st2 = w.poll(now=tue, force_api=True)
        self.assertFalse(st1.is_open)
        self.assertGreaterEqual(st2.next_poll_seconds, st1.next_poll_seconds)
        self.assertGreater(w._backoff, 0)

    def test_transition_opened_closed(self):
        state = {"sid": "99"}

        def fetch():
            return {"session_id": state["sid"]}

        w = SessionWatcher(
            fetch,
            lambda: ["2026-08-04"],
            SessionWatchConfig(min_api_interval_sec=0),
        )
        tue_am = datetime(2026, 8, 4, 10, 0, tzinfo=VN_TZ)
        w.poll(now=tue_am, force_api=True)
        self.assertIsNone(w.consume_transition())  # seed
        state["sid"] = "30"
        w.poll(now=tue_am, force_api=True)
        self.assertEqual(w.consume_transition(), "opened")
        state["sid"] = "99"
        w.poll(now=tue_am, force_api=True)
        self.assertEqual(w.consume_transition(), "closed")


if __name__ == "__main__":
    unittest.main()
