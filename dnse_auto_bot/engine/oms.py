#!/usr/bin/env python3
"""Order management system for DNSE derivative intents.

Policy (partial fills):
  1. Wait until timeout for fill.
  2. If PartiallyFilled and chase_ticks > 0: one modify (chase), wait again.
  3. If still Partial: cancel remainder → CANCELLED (filled_qty retained).
  4. Pending/New after wait: cancel → TIMEOUT.
"""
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

TERMINAL_VALUES = {s.value for s in TERMINAL}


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
    filled_qty: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    reason: str = ""
    error: str = ""
    chase_ticks: int = 0
    timeout_sec: float = 15.0
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def client_order_id(self) -> str:
        return str(self.meta.get("client_order_id") or self.id)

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


def _extract_filled_qty(detail: Dict[str, Any], fallback: int = 0) -> int:
    for key in (
        "filledQuantity",
        "filled_qty",
        "fillQuantity",
        "executedQuantity",
        "matchedQuantity",
        "quantityFilled",
    ):
        if detail.get(key) is not None:
            try:
                return int(float(detail[key]))
            except (TypeError, ValueError):
                pass
    leave = detail.get("leaveQuantity") or detail.get("leavesQuantity")
    qty = detail.get("quantity") or detail.get("orderQuantity")
    if leave is not None and qty is not None:
        try:
            return max(0, int(float(qty)) - int(float(leave)))
        except (TypeError, ValueError):
            pass
    return int(fallback or 0)


class OrderManagementSystem:
    """
    Intent lifecycle with optional chase + timeout cancel.

    - Append-only JSONL audit trail (``path``)
    - Snapshot of non-terminal intents (``active_path``) for restart recovery
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        active_path: Optional[Path] = None,
        min_place_interval_sec: float = 0.35,
        max_places_per_hour: int = 0,
        load_active: bool = True,
    ):
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        if active_path is not None:
            self.active_path = Path(active_path)
        elif self.path is not None:
            self.active_path = self.path.with_name("oms_active.json")
        else:
            self.active_path = None
        if self.active_path:
            self.active_path.parent.mkdir(parents=True, exist_ok=True)
        self.intents: Dict[str, OmsIntent] = {}
        self._last_place_ts: float = 0.0
        self.min_place_interval_sec = float(min_place_interval_sec)
        self.max_places_per_hour = int(max_places_per_hour)
        self._place_timestamps: List[float] = []
        self.timeouts = 0
        self.rejects = 0
        self.fills = 0
        if load_active:
            self.load_active()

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
        intent_id = str(uuid.uuid4())[:12]
        meta_out = dict(meta or {})
        meta_out.setdefault("client_order_id", intent_id)
        intent = OmsIntent(
            id=intent_id,
            symbol=symbol,
            side=side,
            quantity=int(quantity),
            price=price,
            mode=mode,
            reason=reason,
            chase_ticks=int(chase_ticks),
            timeout_sec=float(timeout_sec),
            meta=meta_out,
        )
        self.intents[intent.id] = intent
        self._persist(intent)
        return intent

    def _persist(self, intent: OmsIntent) -> None:
        intent.updated_at = time.time()
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(intent.to_dict(), ensure_ascii=False, default=str) + "\n")
        self.save_active()

    def save_active(self) -> None:
        if not self.active_path:
            return
        payload = {
            "updated_at": time.time(),
            "intents": [i.to_dict() for i in self.open_intents()],
            "stats": {
                "fills": self.fills,
                "rejects": self.rejects,
                "timeouts": self.timeouts,
            },
        }
        self.active_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )

    def load_active(self) -> int:
        """Reload non-terminal intents from snapshot. Returns count loaded."""
        if not self.active_path or not self.active_path.exists():
            return 0
        try:
            raw = json.loads(self.active_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        loaded = 0
        for row in raw.get("intents") or []:
            try:
                intent = OmsIntent.from_dict(row)
            except Exception:
                continue
            if intent.status in TERMINAL_VALUES:
                continue
            self.intents[intent.id] = intent
            loaded += 1
        return loaded

    @staticmethod
    def _order_open(status: str) -> bool:
        return str(status or "") in {"Pending", "New", "PartiallyFilled", "PendingNew"}

    @staticmethod
    def _order_filled(status: str) -> bool:
        return str(status or "") in {"Filled", "FullyFilled"}

    @staticmethod
    def _order_cancelled(status: str) -> bool:
        return str(status or "") in {"Cancelled", "Canceled", "Rejected", "Expired"}

    def resume_with_exchange_orders(
        self,
        orders: Optional[List[Dict[str, Any]]],
        *,
        cancel_orphans: bool = False,
        cancel_fn: Optional[CancelFn] = None,
    ) -> Dict[str, Any]:
        """
        Map non-terminal OMS intents to exchange orders after restart.

        - Open order with matching order_id / clientOrderId → sync status/qty
        - Filled on exchange → Filled
        - Cancelled/rejected on exchange → Cancelled/Rejected
        - Missing on exchange → Cancelled + error=stale_missing
        - Untracked open exchange orders → optional cancel via cancel_fn
        """
        orders = list(orders or [])
        by_id: Dict[str, Dict[str, Any]] = {}
        by_client: Dict[str, Dict[str, Any]] = {}
        for o in orders:
            oid = o.get("id") or o.get("orderId")
            if oid is not None:
                by_id[str(oid)] = o
            cid = o.get("clientOrderId") or o.get("client_order_id")
            if cid is not None:
                by_client[str(cid)] = o

        adopted: List[str] = []
        terminalized: List[Dict[str, Any]] = []
        matched_oids: set = set()

        for intent in list(self.open_intents()):
            matched: Optional[Dict[str, Any]] = None
            if intent.order_id and str(intent.order_id) in by_id:
                matched = by_id[str(intent.order_id)]
            elif intent.client_order_id in by_client:
                matched = by_client[intent.client_order_id]
                oid = matched.get("id") or matched.get("orderId")
                if oid is not None:
                    intent.order_id = str(oid)

            if matched is None:
                intent.status = OmsStatus.CANCELLED.value
                intent.error = "stale_missing"
                terminalized.append({"id": intent.id, "reason": "stale_missing"})
                self._persist(intent)
                continue

            oid = matched.get("id") or matched.get("orderId")
            if oid is not None:
                matched_oids.add(str(oid))
            st = str(matched.get("orderStatus") or matched.get("status") or "")
            intent.filled_qty = _extract_filled_qty(matched, intent.filled_qty)

            if self._order_filled(st):
                intent.status = OmsStatus.FILLED.value
                if intent.filled_qty <= 0:
                    intent.filled_qty = int(intent.quantity)
                self.fills += 1
                terminalized.append({"id": intent.id, "reason": "filled"})
                self._persist(intent)
            elif self._order_cancelled(st):
                if st in {"Rejected", "Expired"}:
                    intent.status = OmsStatus.REJECTED.value
                    self.rejects += 1
                else:
                    intent.status = OmsStatus.CANCELLED.value
                intent.error = st or intent.error
                terminalized.append({"id": intent.id, "reason": st or "cancelled"})
                self._persist(intent)
            elif self._order_open(st):
                if st == "PartiallyFilled":
                    intent.status = OmsStatus.PARTIAL.value
                else:
                    intent.status = OmsStatus.ACK.value
                adopted.append(intent.id)
                self._persist(intent)
            else:
                # Unknown status — keep ACK but record
                intent.status = OmsStatus.ACK.value
                intent.error = f"unknown_status:{st}"
                adopted.append(intent.id)
                self._persist(intent)

        untracked: List[Any] = []
        cancelled_orphans: List[Any] = []
        for o in orders:
            st = str(o.get("orderStatus") or o.get("status") or "")
            if not self._order_open(st):
                continue
            oid = o.get("id") or o.get("orderId")
            if oid is None or str(oid) in matched_oids:
                continue
            untracked.append(oid)
            if cancel_orphans and cancel_fn is not None:
                try:
                    cancel_fn(oid)
                    cancelled_orphans.append(oid)
                except Exception:
                    pass

        self.save_active()
        return {
            "adopted": adopted,
            "terminalized": terminalized,
            "untracked_orders": untracked,
            "cancelled_orphans": cancelled_orphans,
            "open_after": len(self.open_intents()),
        }

    def peek_rate_block(self) -> Optional[str]:
        """Non-blocking hourly cap check (does not sleep for min interval)."""
        if self.max_places_per_hour <= 0:
            return None
        now = time.time()
        cutoff = now - 3600.0
        stamps = [t for t in self._place_timestamps if t >= cutoff]
        if len(stamps) >= self.max_places_per_hour:
            return f"max_places_per_hour={self.max_places_per_hour}"
        return None

    def _rate_limit(self) -> Optional[str]:
        now = time.time()
        elapsed = now - self._last_place_ts
        if elapsed < self.min_place_interval_sec:
            time.sleep(self.min_place_interval_sec - elapsed)
        blocked = self.peek_rate_block()
        if blocked:
            return blocked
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

        place_kwargs = {
            "symbol": intent.symbol,
            "order_type": intent.meta.get("order_type") or "LO",
            "client_order_id": intent.client_order_id,
        }
        try:
            placed = place(
                intent.side,
                intent.price,
                intent.quantity,
                **place_kwargs,
            )
        except TypeError:
            # PlaceFn may not accept client_order_id — retry without it.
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
            intent.filled_qty = _extract_filled_qty(detail)
            if st in {"Filled", "FullyFilled"}:
                intent.status = OmsStatus.FILLED.value
                if intent.filled_qty <= 0:
                    intent.filled_qty = int(intent.quantity)
                self.fills += 1
            elif st in {"PartiallyFilled"}:
                intent.status = OmsStatus.PARTIAL.value
                # One chase attempt, then cancel remainder.
                if modify and intent.chase_ticks > 0 and intent.price is not None:
                    delta = intent.chase_ticks * tick_size
                    new_px = intent.price + delta if intent.side == "NB" else intent.price - delta
                    try:
                        modify(oid, price=round(new_px, 1))
                        detail = wait(oid, timeout=max(3.0, intent.timeout_sec / 2)) or detail
                        st2 = str(detail.get("orderStatus") or "")
                        intent.filled_qty = _extract_filled_qty(detail, intent.filled_qty)
                        if st2 in {"Filled", "FullyFilled"}:
                            intent.status = OmsStatus.FILLED.value
                            if intent.filled_qty <= 0:
                                intent.filled_qty = int(intent.quantity)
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
                try:
                    cancel(oid)
                    intent.status = OmsStatus.TIMEOUT.value
                    self.timeouts += 1
                except Exception as exc:
                    intent.status = OmsStatus.TIMEOUT.value
                    intent.error = str(exc)
                    self.timeouts += 1
            else:
                if oid and st not in {"Cancelled", "Canceled"}:
                    try:
                        cancel(oid)
                    except Exception:
                        pass
                intent.status = st or OmsStatus.ACK.value
        else:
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
            "filled_qty": intent.filled_qty,
            "client_order_id": intent.client_order_id,
        }

    def open_intents(self) -> List[OmsIntent]:
        return [i for i in self.intents.values() if i.status not in TERMINAL_VALUES]

    def stats(self) -> Dict[str, Any]:
        return {
            "n_intents": len(self.intents),
            "open": len(self.open_intents()),
            "fills": self.fills,
            "rejects": self.rejects,
            "timeouts": self.timeouts,
            "active_path": str(self.active_path) if self.active_path else None,
        }
