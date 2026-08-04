#!/usr/bin/env python3
"""
Resilient trading-session watcher for long-running bots.

Combines:
  - VN working-dates calendar (holidays / weekends)
  - Clock schedule for FIO (VN30 futures) or STX/STO (cash stock)
  - Soft DNSE ``get_lastest_session`` poll (never raises; backs off on 429)

The bot can sleep outside hours for months without burning rate limits.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))

# DNSE / KRX: 99 (and often 90) = end-of-day / closed board.
CLOSED_SESSION_IDS: Set[str] = {"0", "90", "99"}

# VN30 futures (FIO) typical windows — Asia/Ho_Chi_Minh.
# Morning 08:45–11:30, afternoon 13:00–14:45, night 19:00–23:30.
DEFAULT_FIO_WINDOWS: Tuple[Tuple[dtime, dtime], ...] = (
    (dtime(8, 45), dtime(11, 30)),
    (dtime(13, 0), dtime(14, 45)),
    (dtime(19, 0), dtime(23, 30)),
)
DAY_ONLY_WINDOWS: Tuple[Tuple[dtime, dtime], ...] = (
    (dtime(8, 45), dtime(11, 30)),
    (dtime(13, 0), dtime(14, 45)),
)
# HOSE / HNX cash (STX/STO): ATO+continuous morning, continuous+ATC afternoon — no night.
DEFAULT_STOCK_WINDOWS: Tuple[Tuple[dtime, dtime], ...] = (
    (dtime(9, 0), dtime(11, 30)),
    (dtime(13, 0), dtime(14, 45)),
)

_STOCK_PRODUCT_GROUPS = {"STX", "STO", "UPX", "STOCK", "ST"}


def resolve_windows(
    product_group: str = "FIO",
    *,
    include_night: bool = True,
    windows: Optional[Sequence[Tuple[dtime, dtime]]] = None,
) -> Tuple[Tuple[dtime, dtime], ...]:
    """Pick clock windows for FIO (derivatives) or STX/STO (cash stock)."""
    if windows:
        return tuple(windows)
    pg = (product_group or "FIO").strip().upper()
    if pg in _STOCK_PRODUCT_GROUPS:
        return DEFAULT_STOCK_WINDOWS
    return DEFAULT_FIO_WINDOWS if include_night else DAY_ONLY_WINDOWS


@dataclass
class SessionStatus:
    is_open: bool
    phase: str  # open | lunch | closed | weekend | holiday | unknown
    reason: str
    session_id: Optional[str] = None
    event_id: Optional[str] = None
    next_poll_seconds: float = 60.0
    source: str = "clock"
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_open": self.is_open,
            "phase": self.phase,
            "reason": self.reason,
            "session_id": self.session_id,
            "event_id": self.event_id,
            "next_poll_seconds": self.next_poll_seconds,
            "source": self.source,
            "details": self.details,
        }


@dataclass
class SessionWatchConfig:
    enabled: bool = True
    product_group: str = "FIO"
    board_id: str = "G1"
    include_night_session: bool = True
    # Optional override; else derived from product_group (FIO vs STX/STO).
    windows: Optional[Tuple[Tuple[dtime, dtime], ...]] = None
    poll_open_sec: float = 60.0
    poll_closed_sec: float = 180.0
    poll_weekend_sec: float = 900.0
    poll_lunch_sec: float = 60.0
    working_dates_ttl_sec: float = 6 * 3600.0
    min_api_interval_sec: float = 45.0
    max_backoff_sec: float = 1800.0
    # When API fails, trust clock+calendar (safer for wait than false open).
    trust_clock_on_api_error: bool = True


FetchSessionFn = Callable[[], Dict[str, Any]]
FetchWorkingDatesFn = Callable[[], List[str]]


def _hm(t: dtime) -> int:
    return t.hour * 60 + t.minute


def _in_window(now_t: dtime, start: dtime, end: dtime) -> bool:
    n, s, e = _hm(now_t), _hm(start), _hm(end)
    if s <= e:
        return s <= n < e
    # overnight wrap (rare for FIO)
    return n >= s or n < e


def clock_phase(
    now: Optional[datetime] = None,
    *,
    include_night: bool = True,
    windows: Optional[Sequence[Tuple[dtime, dtime]]] = None,
    product_group: str = "FIO",
) -> Tuple[str, str]:
    """Return (phase, reason) from local VN clock only."""
    now = now or datetime.now(VN_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=VN_TZ)
    else:
        now = now.astimezone(VN_TZ)
    t = now.timetz().replace(tzinfo=None)
    wins = list(resolve_windows(product_group, include_night=include_night, windows=windows))
    for start, end in wins:
        if _in_window(t, start, end):
            return "open", f"clock_in_window:{start.strftime('%H:%M')}-{end.strftime('%H:%M')}"
    # Lunch gap: between first window end and second window start when present.
    lunch_start = wins[0][1] if wins else dtime(11, 30)
    lunch_end = wins[1][0] if len(wins) > 1 else dtime(13, 0)
    if _hm(lunch_start) <= _hm(t) < _hm(lunch_end):
        return "lunch", "clock_lunch_break"
    return "closed", f"clock_outside:{t.strftime('%H:%M:%S')}"


def session_id_is_closed(session_id: Any) -> bool:
    if session_id is None:
        return False
    sid = str(session_id).strip()
    return sid in CLOSED_SESSION_IDS


def parse_session_row(payload: Any) -> Dict[str, Any]:
    """Normalize get_session / raw tradingSessions payload."""
    if not isinstance(payload, dict):
        return {"session_id": None, "event_id": None, "raw": payload}
    if payload.get("session_id") is not None or payload.get("event_id") is not None:
        return {
            "session_id": payload.get("session_id"),
            "event_id": payload.get("event_id"),
            "time": payload.get("time"),
            "error": payload.get("error"),
            "http_status": payload.get("http_status"),
            "raw": payload.get("raw", payload),
        }
    sessions = payload.get("tradingSessions")
    row = (sessions or [None])[0] if isinstance(sessions, list) else None
    if not isinstance(row, dict):
        row = {}
    return {
        "session_id": row.get("tradingSessionId"),
        "event_id": row.get("eventId"),
        "time": row.get("time"),
        "error": payload.get("error"),
        "http_status": payload.get("http_status") or payload.get("status"),
        "raw": payload,
    }


class SessionWatcher:
    """Stateful soft session poller — never raises out of ``poll()``."""

    def __init__(
        self,
        fetch_session: FetchSessionFn,
        fetch_working_dates: Optional[FetchWorkingDatesFn] = None,
        config: Optional[SessionWatchConfig] = None,
    ):
        self.fetch_session = fetch_session
        self.fetch_working_dates = fetch_working_dates
        self.config = config or SessionWatchConfig()
        self._working_dates: Set[str] = set()
        self._working_dates_fetched_at = 0.0
        self._last_api_at = 0.0
        self._backoff = 0.0
        self._last_status = SessionStatus(
            is_open=False,
            phase="unknown",
            reason="init",
            next_poll_seconds=self.config.poll_closed_sec,
        )
        self._was_open: Optional[bool] = None

    @property
    def last(self) -> SessionStatus:
        return self._last_status

    def consume_transition(self) -> Optional[str]:
        """Return 'opened' | 'closed' if state flipped since last consume, else None."""
        cur = self._last_status.is_open
        prev = self._was_open
        self._was_open = cur
        if prev is None:
            return None
        if cur and not prev:
            return "opened"
        if (not cur) and prev:
            return "closed"
        return None

    def _refresh_working_dates(self, force: bool = False) -> None:
        if self.fetch_working_dates is None:
            return
        now = time.monotonic()
        if (
            not force
            and self._working_dates
            and (now - self._working_dates_fetched_at) < self.config.working_dates_ttl_sec
        ):
            return
        try:
            dates = self.fetch_working_dates() or []
            cleaned = {str(d).strip()[:10] for d in dates if d}
            if cleaned:
                self._working_dates = cleaned
                self._working_dates_fetched_at = now
        except Exception as exc:
            logger.warning("working_dates refresh failed: %s", exc)

    def _calendar_phase(self, now: datetime) -> Optional[Tuple[str, str]]:
        """Return weekend/holiday phase if closed by calendar; else None."""
        self._refresh_working_dates()
        day = now.astimezone(VN_TZ).date() if now.tzinfo else now.replace(tzinfo=VN_TZ).date()
        iso = day.isoformat()
        weekday = day.weekday()  # Mon=0 … Sun=6
        if weekday >= 5:
            return "weekend", f"weekend:{iso}"
        if self._working_dates and iso not in self._working_dates:
            return "holiday", f"not_working_date:{iso}"
        return None

    def _poll_interval(self, phase: str, is_open: bool) -> float:
        cfg = self.config
        base = {
            "open": cfg.poll_open_sec,
            "lunch": cfg.poll_lunch_sec,
            "closed": cfg.poll_closed_sec,
            "weekend": cfg.poll_weekend_sec,
            "holiday": cfg.poll_weekend_sec,
            "unknown": cfg.poll_closed_sec,
        }.get(phase, cfg.poll_closed_sec)
        if is_open:
            base = min(base, cfg.poll_open_sec)
        return max(5.0, float(base) + float(self._backoff))

    def _note_api_error(self, status: Optional[int] = None) -> None:
        # Exponential-ish backoff; stronger on 429.
        step = 60.0 if status == 429 else 30.0
        self._backoff = min(self.config.max_backoff_sec, max(self._backoff * 1.5, step))

    def _note_api_ok(self) -> None:
        self._backoff = max(0.0, self._backoff * 0.5)
        if self._backoff < 5:
            self._backoff = 0.0

    def poll(
        self,
        *,
        force_api: bool = False,
        skip_api: bool = False,
        now: Optional[datetime] = None,
    ) -> SessionStatus:
        """Evaluate market open/closed. Never raises."""
        cfg = self.config
        if not cfg.enabled:
            st = SessionStatus(
                is_open=True,
                phase="open",
                reason="session_watch_disabled",
                next_poll_seconds=cfg.poll_open_sec,
                source="disabled",
            )
            self._last_status = st
            return st

        now = now or datetime.now(VN_TZ)
        details: Dict[str, Any] = {}
        try:
            cal = self._calendar_phase(now)
            if cal is not None:
                phase, reason = cal
                st = SessionStatus(
                    is_open=False,
                    phase=phase,
                    reason=reason,
                    next_poll_seconds=self._poll_interval(phase, False),
                    source="calendar",
                    details={"vn_now": now.astimezone(VN_TZ).isoformat()},
                )
                if not skip_api:
                    self._maybe_touch_api(st, force=force_api, details=details)
                else:
                    st.session_id = self._last_status.session_id
                    st.event_id = self._last_status.event_id
                self._last_status = st
                return st

            clk_phase, clk_reason = clock_phase(
                now,
                include_night=cfg.include_night_session,
                windows=cfg.windows,
                product_group=cfg.product_group,
            )
            details["clock"] = {"phase": clk_phase, "reason": clk_reason}
            details["product_group"] = cfg.product_group

            if skip_api:
                api_row = {
                    "skipped": True,
                    "session_id": self._last_status.session_id,
                    "event_id": self._last_status.event_id,
                }
            else:
                api_row = self._maybe_fetch_session(force=force_api or clk_phase == "open")
            details["api"] = {
                k: api_row.get(k)
                for k in ("session_id", "event_id", "error", "http_status", "skipped")
            }

            sid = api_row.get("session_id")
            eid = api_row.get("event_id")
            api_err = api_row.get("error")
            http_status = api_row.get("http_status")

            if api_err or api_row.get("skipped"):
                # Clock-only decision (API skipped or soft-failed)
                if api_row.get("skipped") and self._last_status.session_id is not None:
                    # Keep last API closed/open hint when skipping API.
                    if session_id_is_closed(self._last_status.session_id) and clk_phase != "open":
                        is_open = False
                        phase = clk_phase if clk_phase != "open" else "closed"
                        reason = f"{clk_reason};cached_api_closed:{self._last_status.session_id}"
                        source = "clock+cache"
                        sid = self._last_status.session_id
                        eid = self._last_status.event_id
                    elif not session_id_is_closed(self._last_status.session_id) and clk_phase == "open":
                        is_open = True
                        phase = "open"
                        reason = f"{clk_reason};cached_api_open:{self._last_status.session_id}"
                        source = "clock+cache"
                        sid = self._last_status.session_id
                        eid = self._last_status.event_id
                    else:
                        is_open = clk_phase == "open" and cfg.trust_clock_on_api_error
                        phase = clk_phase if clk_phase != "open" or is_open else "unknown"
                        reason = clk_reason
                        source = "clock"
                else:
                    is_open = clk_phase == "open" and cfg.trust_clock_on_api_error
                    phase = clk_phase if clk_phase != "open" or is_open else "unknown"
                    reason = clk_reason if not api_err else f"{clk_reason};api_error:{api_err}"
                    source = "clock" if api_row.get("skipped") else "clock+api_error"
            elif sid is None and eid is None:
                is_open = clk_phase == "open"
                phase = clk_phase
                reason = f"{clk_reason};api_empty"
                source = "clock"
            elif session_id_is_closed(sid):
                is_open = False
                phase = "closed" if clk_phase != "lunch" else "lunch"
                reason = f"api_session_closed:{sid}"
                source = "api"
            else:
                if clk_phase == "open":
                    is_open = True
                    phase = "open"
                    reason = f"api_session_open:{sid}"
                    source = "api+clock"
                elif clk_phase == "lunch":
                    is_open = False
                    phase = "lunch"
                    reason = f"lunch;api_session:{sid}"
                    source = "clock+api"
                else:
                    is_open = True
                    phase = "open"
                    reason = f"api_session_active_offclock:{sid}"
                    source = "api"

            st = SessionStatus(
                is_open=is_open,
                phase=phase,
                reason=reason,
                session_id=str(sid) if sid is not None else None,
                event_id=str(eid) if eid is not None else None,
                next_poll_seconds=self._poll_interval(phase, is_open),
                source=source,
                details={
                    "vn_now": now.astimezone(VN_TZ).isoformat(),
                    **details,
                    "http_status": http_status,
                    "backoff": self._backoff,
                },
            )
            self._last_status = st
            return st
        except Exception as exc:
            logger.exception("session_watch.poll failed")
            st = SessionStatus(
                is_open=False,
                phase="unknown",
                reason=f"poll_exception:{exc}",
                next_poll_seconds=self._poll_interval("unknown", False),
                source="error",
                details={"error": str(exc)},
            )
            self._last_status = st
            return st

    def _maybe_touch_api(self, st: SessionStatus, *, force: bool, details: Dict[str, Any]) -> None:
        row = self._maybe_fetch_session(force=force)
        details["api"] = {k: row.get(k) for k in ("session_id", "event_id", "error", "http_status", "skipped")}
        st.details.update(details)
        if row.get("session_id") is not None:
            st.session_id = str(row.get("session_id"))
        if row.get("event_id") is not None:
            st.event_id = str(row.get("event_id"))

    def _maybe_fetch_session(self, *, force: bool = False) -> Dict[str, Any]:
        now = time.monotonic()
        min_gap = max(self.config.min_api_interval_sec, self._backoff)
        if not force and self._last_api_at and (now - self._last_api_at) < min_gap:
            return {"skipped": True, "session_id": self._last_status.session_id, "event_id": self._last_status.event_id}
        self._last_api_at = now
        try:
            raw = self.fetch_session() or {}
            row = parse_session_row(raw)
            http_status = row.get("http_status")
            if row.get("error") or (isinstance(http_status, int) and http_status >= 400):
                self._note_api_error(http_status if isinstance(http_status, int) else None)
            else:
                self._note_api_ok()
            return row
        except Exception as exc:
            self._note_api_error(None)
            return {"error": str(exc), "session_id": None, "event_id": None}
