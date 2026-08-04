#!/usr/bin/env python3
"""Minimal order management system for DNSE derivative intents."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class OmsStatus(str, Enum):
    INTENT = "Intent"
    SUBMITTED = "Submitted"
    ACK = "Ack"
    PARTIAL = "Partial"
    FILLED = "Filled"
    REJECTED = "Rejected"
    CANCELLED = "Cancelled"
    TIMEOUT = "Timeout"


TERMINAL = {
    OmsStatus.FILLED,
    OmsStatus.REJECTED,
    OmsStatus.CANCELLED,
    OmsStatus.TIMEOUT,
}


@dataclass
class OmsIntent:
    id: str
    symbol: str
    side: str
    quantity: int
    price: Optional[float]
    mode: str
    status: str = OmsStatus.INTENT.value
    order_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    reason: str = ""
    error: str = ""
    chase_ticks: int = 0
    timeout_sec: float = 15.0
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OmsIntent":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


PlaceFn = Callable[..., Dict[str, Any]]
WaitFn = Callable[..., Dict[str, Any]]
CancelFn = Callable[..., Dict[str, Any]]
ModifyFn = Callable[..., Dict[str, Any]]


class OrderManagementSystem:
    """
    Intent lifecycle with optional chase + timeout cancel.

    Persists append-only JSONL for audit.
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        min_place_interval_sec: float = 0.35,
        max_places_per_hour: int = 0,
    ):
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.intents: Dict[str, OmsIntent] = {}
        self._last_place_ts: float = 0.0
        self.min_place_interval_sec = float(min_place_interval_sec)
        self.max_places_per_hour = int(max_places_per_hour)
        self._place_timestamps: List[float] = []
        self.timeouts = 0
        self.rejects = 0
        self.fills = 0

    def create(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        price: Optional[float],
        mode: str,
        reason: str = "",
        chase_ticks: int = 0,
        timeout_sec: float = 15.0,
        meta: Optional[Dict[str, Any]] = None,
    ) -> OmsIntent:
        intent = OmsIntent(
            id=str(uuid.uuid4())[:12],
            symbol=symbol,
            side=side,
            quantity=int(quantity),
            price=price,
            mode=mode,
            reason=reason,
            chase_ticks=int(chase_ticks),
            timeout_sec=float(timeout_sec),
            meta=dict(meta or {}),
        )
        self.intents[intent.id] = intent
        self._persist(intent)
        return intent

    def _persist(self, intent: OmsIntent) -> None:
        intent.updated_at = time.time()
        if not self.path:
            return
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(intent.to_dict(), ensure_ascii=False, default=str) + "\n")

    def _rate_limit(self) -> Optional[str]:
        now = time.time()
        elapsed = now - self._last_place_ts
        if elapsed < self.min_place_interval_sec:
            time.sleep(self.min_place_interval_sec - elapsed)
        if self.max_places_per_hour > 0:
            cutoff = now - 3600.0
            self._place_timestamps = [t for t in self._place_timestamps if t >= cutoff]
            if len(self._place_timestamps) >= self.max_places_per_hour:
                return f"max_places_per_hour={self.max_places_per_hour}"
        return None

    def execute_live(
        self,
        intent: OmsIntent,
        *,
        place: PlaceFn,
        wait: WaitFn,
        cancel: CancelFn,
        modify: Optional[ModifyFn] = None,
        tick_size: float = 0.1,
    ) -> Dict[str, Any]:
        blocked = self._rate_limit()
        if blocked:
            intent.status = OmsStatus.REJECTED.value
            intent.error = blocked
            self.rejects += 1
            self._persist(intent)
            return {"skipped": True, "reason": blocked, "intent": intent.to_dict()}

        intent.status = OmsStatus.SUBMITTED.value
        self._persist(intent)
        self._last_place_ts = time.time()
        self._place_timestamps.append(self._last_place_ts)

        try:
            placed = place(
                intent.side,
                intent.price,
                intent.quantity,
                symbol=intent.symbol,
                order_type=intent.meta.get("order_type") or "LO",
            )
        except Exception as exc:
            intent.status = OmsStatus.REJECTED.value
            intent.error = str(exc)
            self.rejects += 1
            self._persist(intent)
            return {"error": str(exc), "intent": intent.to_dict()}

        oid = placed.get("order_id")
        intent.order_id = str(oid) if oid is not None else None
        intent.status = OmsStatus.ACK.value
        status = str(placed.get("status") or "")
        self._persist(intent)

        detail: Dict[str, Any] = {}
        if oid:
            detail = wait(oid, timeout=intent.timeout_sec) or {}
            st = str(detail.get("orderStatus") or status or "")
            if st in {"Filled", "FullyFilled"}:
                intent.status = OmsStatus.FILLED.value
                self.fills += 1
            elif st in {"PartiallyFilled"}:
                intent.status = OmsStatus.PARTIAL.value
                # Optional chase
                if modify and intent.chase_ticks > 0 and intent.price is not None:
                    delta = intent.chase_ticks * tick_size
                    new_px = intent.price + delta if intent.side == "NB" else intent.price - delta
                    try:
                        modify(oid, price=round(new_px, 1))
                        detail = wait(oid, timeout=max(3.0, intent.timeout_sec / 2)) or detail
                        st2 = str(detail.get("orderStatus") or "")
                        if st2 in {"Filled", "FullyFilled"}:
                            intent.status = OmsStatus.FILLED.value
                            self.fills += 1
                    except Exception as exc:
                        intent.error = f"chase_failed:{exc}"
                if intent.status == OmsStatus.PARTIAL.value:
                    try:
                        cancel(oid)
                        intent.status = OmsStatus.CANCELLED.value
                    except Exception:
                        intent.status = OmsStatus.TIMEOUT.value
                        self.timeouts += 1
            elif st in {"Rejected", "Expired"}:
                intent.status = OmsStatus.REJECTED.value
                intent.error = str(detail.get("error") or st)
                self.rejects += 1
            elif st in {"Pending", "New", "PendingNew"}:
                # timeout path — cancel working order
                try:
                    cancel(oid)
                    intent.status = OmsStatus.TIMEOUT.value
                    self.timeouts += 1
                except Exception as exc:
                    intent.status = OmsStatus.TIMEOUT.value
                    intent.error = str(exc)
                    self.timeouts += 1
            else:
                # Unknown — treat non-filled as cancel attempt
                if oid and st not in {"Cancelled", "Canceled"}:
                    try:
                        cancel(oid)
                    except Exception:
                        pass
                intent.status = st or OmsStatus.ACK.value
        else:
            # No order id — often immediate reject body
            if str(status).lower() in {"rejected", "error"} or placed.get("body"):
                intent.status = OmsStatus.REJECTED.value
                intent.error = str(placed.get("body") or status or "no_order_id")
                self.rejects += 1

        self._persist(intent)
        return {
            "place": placed,
            "detail": detail,
            "intent": intent.to_dict(),
            "oms_status": intent.status,
        }

    def open_intents(self) -> List[OmsIntent]:
        return [i for i in self.intents.values() if i.status not in {s.value for s in TERMINAL}]

    def stats(self) -> Dict[str, Any]:
        return {
            "n_intents": len(self.intents),
            "open": len(self.open_intents()),
            "fills": self.fills,
            "rejects": self.rejects,
            "timeouts": self.timeouts,
        }
