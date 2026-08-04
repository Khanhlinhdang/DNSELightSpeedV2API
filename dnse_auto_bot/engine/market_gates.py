#!/usr/bin/env python3
"""Session / tradability / stale-quote gates before strategy evaluation."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class GateDecision:
    ok: bool
    reason: str = "ok"
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketGateConfig:
    require_session: bool = True
    require_tradable: bool = True
    max_quote_age_ms: float = 0.0  # 0 = disabled
    allow_sessions: Optional[List[str]] = None  # e.g. continuous / CONTINUOUS
    symbol_allowlist: Optional[List[str]] = None


def _session_name(session: Any) -> str:
    if session is None:
        return ""
    if isinstance(session, dict):
        for k in ("status", "session", "tradingSession", "name", "state"):
            v = session.get(k)
            if v is not None:
                return str(v).upper()
        return str(session).upper()
    return str(session).upper()


def check_symbol_allowlist(symbol: str, allowlist: Optional[List[str]]) -> GateDecision:
    if not allowlist:
        return GateDecision(True, "ok")
    allowed: Set[str] = {s.strip().upper() for s in allowlist if s}
    if symbol.strip().upper() not in allowed:
        return GateDecision(False, f"symbol_not_in_allowlist:{symbol}", {"allowlist": sorted(allowed)})
    return GateDecision(True, "ok")


def check_tradable(is_tradable: bool, *, enabled: bool = True) -> GateDecision:
    if not enabled:
        return GateDecision(True, "tradable_check_disabled")
    if not is_tradable:
        return GateDecision(False, "symbol_not_tradable")
    return GateDecision(True, "ok")


def check_session(
    session: Any,
    *,
    require_session: bool = True,
    allow_sessions: Optional[List[str]] = None,
) -> GateDecision:
    if not require_session:
        return GateDecision(True, "session_check_disabled")
    name = _session_name(session)
    if not name:
        # Outside hours APIs may return empty — block entries when required
        return GateDecision(False, "session_unknown", {"session": session})
    allowed = allow_sessions or [
        "CONTINUOUS",
        "CONTINUOUS_MATCHING",
        "OPEN",
        "LO",
        "TRADING",
        "ATO",
        "ATC",
        "INTERMISSION",
    ]
    allowed_u = {a.upper() for a in allowed}
    # Soft allow if any token matches
    if any(tok in name for tok in allowed_u) or name in allowed_u:
        return GateDecision(True, "ok", {"session": name})
    # DNSE FIO often returns board/status blobs — if we have any status, allow unless HALT
    if "HALT" in name or "CLOSED" in name or "BREAK" in name:
        return GateDecision(False, f"session_blocked:{name}", {"session": name})
    return GateDecision(True, "ok", {"session": name})


def check_quote_freshness(
    quote: Optional[Dict[str, Any]],
    *,
    max_age_ms: float = 0.0,
    now: Optional[float] = None,
) -> GateDecision:
    if max_age_ms <= 0:
        return GateDecision(True, "quote_age_disabled")
    if not quote:
        return GateDecision(False, "quote_missing")
    ts = None
    for k in ("ts", "timestamp", "time", "updatedAt", "sendingTime"):
        if quote.get(k) is not None:
            ts = quote.get(k)
            break
    if ts is None:
        # No timestamp on quote — do not block (DNSE quotes often omit age)
        return GateDecision(True, "quote_ts_missing", {"quote_keys": list(quote.keys())[:12]})
    try:
        tsf = float(ts)
        # ms vs seconds heuristic
        if tsf > 1e12:
            tsf = tsf / 1000.0
        elif tsf > 1e10:
            tsf = tsf / 1000.0
        age_ms = (float(now if now is not None else time.time()) - tsf) * 1000.0
    except (TypeError, ValueError):
        return GateDecision(True, "quote_ts_unparsed")
    if age_ms > max_age_ms:
        return GateDecision(False, f"quote_stale_ms={age_ms:.0f}", {"age_ms": age_ms})
    return GateDecision(True, "ok", {"age_ms": age_ms})


def evaluate_market_gates(
    *,
    symbol: str,
    session: Any = None,
    is_tradable: bool = True,
    quote: Optional[Dict[str, Any]] = None,
    cfg: Optional[MarketGateConfig] = None,
) -> GateDecision:
    """Run all market gates; first failure wins."""
    cfg = cfg or MarketGateConfig()
    for check in (
        check_symbol_allowlist(symbol, cfg.symbol_allowlist),
        check_tradable(is_tradable, enabled=cfg.require_tradable),
        check_session(session, require_session=cfg.require_session, allow_sessions=cfg.allow_sessions),
        check_quote_freshness(quote, max_age_ms=cfg.max_quote_age_ms),
    ):
        if not check.ok:
            return check
    return GateDecision(True, "ok")
