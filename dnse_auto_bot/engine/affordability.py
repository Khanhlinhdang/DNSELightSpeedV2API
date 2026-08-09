#!/usr/bin/env python3
"""Derivative affordability preflight helpers for the auto-bot engine."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    pass  # trader is duck-typed


@dataclass
class AffordabilitySnapshot:
    symbol: str
    side: str  # NB | NS
    want_qty: int
    qmax: int
    remain_secure: int
    affordable: bool
    effective_qty: int
    reason: str = ""
    checked_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "want_qty": self.want_qty,
            "qmax": self.qmax,
            "remain_secure": self.remain_secure,
            "affordable": self.affordable,
            "effective_qty": self.effective_qty,
            "reason": self.reason,
            "checked_at": self.checked_at,
        }


def qmax_for_side(ppse: Optional[Dict[str, Any]], side: str) -> int:
    ppse = ppse or {}
    side_u = str(side or "NB").upper()
    if side_u in {"NS", "SELL", "SHORT"}:
        return int(ppse.get("qmax_sell") or ppse.get("qmaxSell") or 0)
    return int(ppse.get("qmax_buy") or ppse.get("qmaxBuy") or 0)


def evaluate_affordability(
    *,
    symbol: str,
    side: str,
    want_qty: int,
    ppse: Optional[Dict[str, Any]],
    remain_secure: int = 0,
    require_affordable: bool = True,
    dynamic_size_to_qmax: bool = False,
    min_remain_secure: int = 0,
) -> AffordabilitySnapshot:
    """
    Decide whether an entry of ``want_qty`` is affordable given PPSE qmax.

    When ``dynamic_size_to_qmax`` is True, clamp qty to qmax (min 0).
    When ``require_affordable`` and effective qty < want (or 0), mark not affordable.
    When ``min_remain_secure`` > 0 and remain is below it, mark underfunded.
    """
    want = max(0, int(want_qty or 0))
    qmax = qmax_for_side(ppse, side)
    remain = int(remain_secure or 0)
    now = time.time()
    min_remain = max(0, int(min_remain_secure or 0))

    if want <= 0:
        return AffordabilitySnapshot(
            symbol=symbol,
            side=side,
            want_qty=want,
            qmax=qmax,
            remain_secure=remain,
            affordable=True,
            effective_qty=0,
            reason="qty_zero",
            checked_at=now,
        )

    if dynamic_size_to_qmax:
        effective = min(want, qmax) if qmax > 0 else 0
    else:
        effective = want if qmax >= want else 0

    if not require_affordable:
        return AffordabilitySnapshot(
            symbol=symbol,
            side=side,
            want_qty=want,
            qmax=qmax,
            remain_secure=remain,
            affordable=True,
            effective_qty=want,
            reason="require_affordable_off",
            checked_at=now,
        )

    if min_remain > 0 and remain < min_remain:
        return AffordabilitySnapshot(
            symbol=symbol,
            side=side,
            want_qty=want,
            qmax=qmax,
            remain_secure=remain,
            affordable=False,
            effective_qty=0,
            reason="underfunded",
            checked_at=now,
        )

    if effective <= 0 or (not dynamic_size_to_qmax and qmax < want):
        return AffordabilitySnapshot(
            symbol=symbol,
            side=side,
            want_qty=want,
            qmax=qmax,
            remain_secure=remain,
            affordable=False,
            effective_qty=0,
            reason="underfunded",
            checked_at=now,
        )

    return AffordabilitySnapshot(
        symbol=symbol,
        side=side,
        want_qty=want,
        qmax=qmax,
        remain_secure=remain,
        affordable=True,
        effective_qty=effective,
        reason="ok" if effective == want else "sized_to_qmax",
        checked_at=now,
    )


def evaluate_affordability_from_ppse_payload(
    *,
    symbol: str,
    side: str,
    want_qty: int,
    ppse: Optional[Dict[str, Any]],
    balances: Optional[Dict[str, Any]] = None,
    remain_secure: Optional[int] = None,
    require_affordable: bool = True,
    dynamic_size_to_qmax: bool = False,
    min_remain_secure: int = 0,
) -> AffordabilitySnapshot:
    """
    Map trader/SDK PPSE + balance payloads onto ``evaluate_affordability``.

    Accepts both snake_case and camelCase PPSE keys.
    """
    bal = balances or {}
    remain = remain_secure
    if remain is None:
        remain = int(bal.get("remain_secure") or bal.get("remainSecure") or 0)
    return evaluate_affordability(
        symbol=symbol,
        side=side,
        want_qty=want_qty,
        ppse=ppse,
        remain_secure=int(remain or 0),
        require_affordable=require_affordable,
        dynamic_size_to_qmax=dynamic_size_to_qmax,
        min_remain_secure=min_remain_secure,
    )


def refresh_affordability_from_trader(
    trader: Any,
    *,
    symbol: str,
    side: str,
    want_qty: int,
    price: Optional[float] = None,
    require_affordable: bool = True,
    dynamic_size_to_qmax: bool = False,
    min_remain_secure: int = 0,
) -> AffordabilitySnapshot:
    """Fresh PPSE + balances from trader, then evaluate with shared reason codes."""
    ppse = trader.get_ppse(symbol, price=price) if hasattr(trader, "get_ppse") else {}
    bal = trader.get_balances() if hasattr(trader, "get_balances") else {}
    return evaluate_affordability_from_ppse_payload(
        symbol=symbol,
        side=side,
        want_qty=want_qty,
        ppse=ppse,
        balances=bal,
        require_affordable=require_affordable,
        dynamic_size_to_qmax=dynamic_size_to_qmax,
        min_remain_secure=min_remain_secure,
    )


class AffordabilityTracker:
    """Throttle affordability checks and retain last snapshot per symbol."""

    def __init__(self, min_interval_sec: float = 15.0):
        self.min_interval_sec = float(min_interval_sec)
        self._last: Dict[str, AffordabilitySnapshot] = {}
        self._last_check_ts: Dict[str, float] = {}

    def should_check(self, symbol: str, *, force: bool = False) -> bool:
        if force:
            return True
        last = self._last_check_ts.get(symbol, 0.0)
        return (time.time() - last) >= self.min_interval_sec

    def remember(self, snap: AffordabilitySnapshot) -> AffordabilitySnapshot:
        self._last[snap.symbol] = snap
        self._last_check_ts[snap.symbol] = snap.checked_at or time.time()
        return snap

    def last(self, symbol: str) -> Optional[AffordabilitySnapshot]:
        return self._last.get(symbol)

    def snapshot(self) -> Dict[str, Any]:
        return {k: v.to_dict() for k, v in self._last.items()}
