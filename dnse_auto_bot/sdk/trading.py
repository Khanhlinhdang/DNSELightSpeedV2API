#!/usr/bin/env python3
"""
DerivativeTrading — high-level facade for DNSE index-futures auto trading.

Design goals
------------
- Call APIs with friendly symbols like ``VN30F1M``; the class resolves the
  exchange contract code (``41I1G8000``) automatically for orders / PPSE / quotes.
- Cover the full bot surface: auth, market data, risk, orders, positions, WS.
- Keep DNSEClientV2 as the transport; this class is the trading domain layer.

Quick start
-----------
>>> from dnse_auto_bot import DerivativeTrading
>>> bot = DerivativeTrading(default_symbol="VN30F1M")
>>> bot.ensure_trading_token()          # email OTP → trading token
>>> snap = bot.snapshot()               # limits / quote / margin / positions
>>> bot.buy(price=snap["quote"]["bid"], quantity=1)
"""
from __future__ import annotations

import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from dnse_auto_bot.sdk.client import DNSEAPIError, DNSEClientV2
from dnse_auto_bot.sdk.order_utils import (
    DERIVATIVE_LOT_SIZE,
    DERIVATIVE_TICK_SIZE,
    DerivativeOrderLimits,
    OrderValidationError,
    normalize_derivative_order_price,
)

JsonDict = Dict[str, Any]
logger = logging.getLogger(__name__)

__all__ = [
    "DerivativeTrading",
    "ResolvedSymbol",
    "OrderRiskConfig",
    "RiskConfig",  # backward-compatible alias
    "DNSEAPIError",
    "OrderValidationError",
]

MARKET_TYPE = "DERIVATIVE"
PRODUCT_GROUP = "FIO"
BOARD_ID = "G1"


@dataclass(frozen=True)
class ResolvedSymbol:
    """Friendly trading symbol + exchange contract mapping."""

    input: str
    contract: str
    trading: str
    symbol_type: str
    name: str = ""

    @property
    def order_symbol(self) -> str:
        """Symbol used in post/put/cancel order payloads (contract code)."""
        return self.contract

    @property
    def ohlc_symbol(self) -> str:
        """Symbol used in OHLC REST / many WS channels (symbolType)."""
        return self.trading

    def to_dict(self) -> JsonDict:
        return asdict(self)


@dataclass
class OrderRiskConfig:
    """Hard gates used before sending live derivative orders."""

    max_quantity: int = 1
    require_affordable: bool = True
    allow_qmax_warning: bool = False
    clamp_price: bool = True
    default_quantity: int = 1
    dry_run: bool = False
    # Soft informational only — does not block unless require_affordable=True.
    min_remain_secure: int = 0


# Backward-compatible alias
RiskConfig = OrderRiskConfig


class DerivativeTrading:
    """
    Professional DNSE derivative trading facade for automation bots.

    Symbol convention
    -----------------
    Pass either ``VN30F1M`` (symbolType) or ``41I1G8000`` (contract). Internally:

    - **Orders / PPSE / latest quote-trade / secdef** → contract code
    - **OHLC REST / loanPackages query** → symbolType (``VN30F1M``)
    - **WebSocket** → resolves per channel (quotes/trades → contract, OHLC → trading)

    All public methods accept ``symbol=`` optionally and fall back to
    ``default_symbol``.
    """

    MARKET_TYPE = MARKET_TYPE

    def __init__(
        self,
        client: Optional[DNSEClientV2] = None,
        *,
        default_symbol: str = "VN30F1M",
        account_no: Optional[str] = None,
        risk: Optional[RiskConfig] = None,
        trading_token: Optional[str] = None,
        loan_package_id: Optional[int] = None,
        env_file: Optional[Union[str, Path]] = None,
        raise_on_error: bool = False,
    ):
        self.client = client or DNSEClientV2(
            env_file=env_file, raise_on_error=raise_on_error
        )
        self.default_symbol = (default_symbol or "VN30F1M").strip().upper()
        self.account_no = account_no or self.client.default_account_no()
        self.risk = risk or RiskConfig()
        # In-memory only; auto-bot obtains token via email OTP (no TRADING_TOKEN env shortcut).
        self._trading_token = trading_token
        self._loan_package_id = loan_package_id
        self._resolve_cache: Dict[str, ResolvedSymbol] = {}
        self._loan_cache: Dict[str, int] = {}
        self._events: List[JsonDict] = []

    # ------------------------------------------------------------------
    # Event / diagnostics
    # ------------------------------------------------------------------
    def _emit(self, event: str, **payload: Any) -> None:
        row = {"ts": time.time(), "event": event, **payload}
        self._events.append(row)
        logger.info("%s %s", event, {k: v for k, v in payload.items() if k != "body"})

    @property
    def events(self) -> List[JsonDict]:
        return list(self._events)

    def clear_events(self) -> None:
        self._events.clear()

    # ------------------------------------------------------------------
    # Symbol resolution
    # ------------------------------------------------------------------
    def resolve(self, symbol: Optional[str] = None, *, refresh: bool = False) -> ResolvedSymbol:
        """
        Resolve ``VN30F1M`` / ``41I1G8000`` → :class:`ResolvedSymbol`.

        Cached after first lookup. Pass ``refresh=True`` to reload FU list.
        """
        needle = (symbol or self.default_symbol or "").strip().upper()
        if not needle:
            raise OrderValidationError("symbol is required")
        if not refresh and needle in self._resolve_cache:
            return self._resolve_cache[needle]

        raw = self.client.resolve_derivative_instrument(needle)
        resolved = ResolvedSymbol(
            input=needle,
            contract=str(raw["contract_symbol"]),
            trading=str(raw["trading_symbol"]),
            symbol_type=str(raw.get("symbol_type") or raw["trading_symbol"]),
            name=str(raw.get("name") or ""),
        )
        # Cache under all known aliases.
        for key in {needle, resolved.contract.upper(), resolved.trading.upper()}:
            self._resolve_cache[key] = resolved
        self._emit("resolve", symbol=needle, contract=resolved.contract, trading=resolved.trading)
        return resolved

    def contract_of(self, symbol: Optional[str] = None) -> str:
        return self.resolve(symbol).contract

    def trading_of(self, symbol: Optional[str] = None) -> str:
        return self.resolve(symbol).trading

    def list_instruments(self, *, enrich_quotes: bool = True) -> List[JsonDict]:
        """All listed FU/DVX futures with optional live quote/trade."""
        rows = self.client.list_derivative_instruments(enrich_quotes=enrich_quotes)
        for row in rows:
            try:
                self.resolve(str(row.get("symbolType") or row.get("symbol")))
            except Exception:
                pass
        return rows

    # ------------------------------------------------------------------
    # Auth / trading token
    # ------------------------------------------------------------------
    @property
    def trading_token(self) -> Optional[str]:
        return self._trading_token

    @trading_token.setter
    def trading_token(self, value: Optional[str]) -> None:
        self._trading_token = value

    def ensure_trading_token(
        self,
        *,
        otp: Optional[str] = None,
        force_refresh: bool = False,
        send_otp: bool = True,
        read_from_email: bool = True,
        email_timeout: float = 90.0,
    ) -> str:
        """
        Canonical auto-bot token flow:

          send_email_otp → IMAP read OTP → create_trading_token

        Reuses in-memory token for the process lifetime unless ``force_refresh``.
        """
        if self._trading_token and not force_refresh:
            return self._trading_token
        info = self.client.obtain_trading_token(
            otp=otp,
            send_otp=send_otp,
            read_from_email=read_from_email,
            email_timeout=email_timeout,
        )
        self._trading_token = str(info["trading_token"])
        self._emit(
            "trading_token",
            via="email_otp",
            otp_len=len(str(info.get("otp") or "")),
            send_status=info.get("send_status"),
        )
        return self._trading_token

    def _require_token(self) -> str:
        """Always resolve via email-OTP flow when missing."""
        return self.ensure_trading_token()

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------
    def get_limits(self, symbol: Optional[str] = None, board_id: str = BOARD_ID) -> DerivativeOrderLimits:
        return self.client.get_derivative_order_limits(self.resolve(symbol).contract, board_id=board_id)

    def normalize_price(
        self,
        price: Union[int, float],
        symbol: Optional[str] = None,
        *,
        clamp: Optional[bool] = None,
    ) -> JsonDict:
        limits = self.get_limits(symbol)
        return normalize_derivative_order_price(
            price,
            floor=limits.floor,
            ceiling=limits.ceiling,
            tick=limits.tick_size,
            clamp=self.risk.clamp_price if clamp is None else clamp,
        )

    def get_quote(self, symbol: Optional[str] = None, board_id: str = BOARD_ID) -> Optional[JsonDict]:
        """Latest BBO for the contract. Returns first quote row or None."""
        code = self.contract_of(symbol)
        status, body = self.client.get_latest_quote(code, board_id=board_id)
        if status >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            raise DNSEAPIError(
                "get_latest_quote failed",
                status=status,
                code=code,
                body=body,
                method="get_quote",
            )
        quotes = (body or {}).get("quotes") if isinstance(body, dict) else None
        row = (quotes or [None])[0]
        if not row:
            return None
        bid = ((row.get("bid") or [{}])[0] or {}).get("price")
        ask = ((row.get("offer") or row.get("ask") or [{}])[0] or {}).get("price")
        return {
            "symbol": code,
            "trading": self.trading_of(symbol),
            "bid": bid,
            "ask": ask,
            "raw": row,
        }

    def get_trade(self, symbol: Optional[str] = None, board_id: str = BOARD_ID) -> Optional[JsonDict]:
        code = self.contract_of(symbol)
        status, body = self.client.get_latest_trade(code, board_id=board_id)
        if status >= 400:
            raise DNSEAPIError(
                "get_latest_trade failed",
                status=status,
                body=body,
                method="get_trade",
            )
        trades = (body or {}).get("trades") if isinstance(body, dict) else None
        row = (trades or [None])[0]
        if not row:
            return None
        return {
            "symbol": code,
            "trading": self.trading_of(symbol),
            "match_price": row.get("matchPrice"),
            "match_qty": row.get("matchQtty"),
            "volume": row.get("totalVolumeTraded"),
            "raw": row,
        }

    def get_last_price(self, symbol: Optional[str] = None) -> Optional[float]:
        trade = self.get_trade(symbol)
        if trade and trade.get("match_price") is not None:
            return float(trade["match_price"])
        quote = self.get_quote(symbol)
        if quote:
            for key in ("bid", "ask"):
                if quote.get(key) is not None:
                    return float(quote[key])
        limits = self.get_limits(symbol)
        return float(limits.basic_price)

    def get_ohlc(
        self,
        symbol: Optional[str] = None,
        *,
        resolution: str = "5",
        lookback_days: int = 5,
        from_ts: Optional[int] = None,
        to_ts: Optional[int] = None,
    ) -> JsonDict:
        """
        Historical OHLC bars.

        Uses ``symbolType`` (``VN30F1M``) — required by DERIVATIVE bar API.
        """
        trading = self.trading_of(symbol)
        now = int(time.time())
        to_ts = int(to_ts or now)
        from_ts = int(from_ts or (to_ts - lookback_days * 86400))
        status, body = self.client.get_ohlc(
            "DERIVATIVE",
            query={
                "symbol": trading,
                "resolution": resolution,
                "from": from_ts,
                "to": to_ts,
            },
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_ohlc(DERIVATIVE) failed",
                status=status,
                body=body,
                method="get_ohlc",
            )
        body = body or {}
        return {
            "symbol": trading,
            "contract": self.contract_of(symbol),
            "resolution": resolution,
            "t": list(body.get("t") or []),
            "o": [float(x) for x in (body.get("o") or [])],
            "h": [float(x) for x in (body.get("h") or [])],
            "l": [float(x) for x in (body.get("l") or [])],
            "c": [float(x) for x in (body.get("c") or [])],
            "v": [float(x) for x in (body.get("v") or [])],
            "raw": body,
        }

    def get_session(
        self,
        board_id: str = BOARD_ID,
        *,
        product_group: str = PRODUCT_GROUP,
        raise_on_error: bool = True,
    ) -> JsonDict:
        """Latest board trading session. Soft-fail when ``raise_on_error=False``."""
        try:
            status, body = self.client.get_lastest_session(product_group, board_id)
        except Exception as exc:
            if raise_on_error:
                raise
            return {
                "raw": None,
                "session_id": None,
                "event_id": None,
                "time": None,
                "market_id": None,
                "board_id": board_id,
                "error": str(exc),
                "http_status": None,
            }
        if status >= 400:
            if not raise_on_error:
                return {
                    "raw": body,
                    "session_id": None,
                    "event_id": None,
                    "time": None,
                    "market_id": None,
                    "board_id": board_id,
                    "error": f"http_{status}",
                    "http_status": status,
                }
            raise DNSEAPIError(
                f"get_lastest_session({product_group}) failed",
                status=status,
                body=body,
                method="get_session",
            )
        sessions = (body or {}).get("tradingSessions") if isinstance(body, dict) else []
        row = (sessions or [None])[0] or {}
        return {
            "raw": body,
            "session_id": row.get("tradingSessionId"),
            "event_id": row.get("eventId"),
            "time": row.get("time"),
            "market_id": row.get("marketId"),
            "board_id": row.get("boardId") or board_id,
            "http_status": status,
        }

    def get_working_dates(self, *, raise_on_error: bool = True) -> List[str]:
        """Exchange working dates (YYYY-MM-DD). Soft-fail returns ``[]``."""
        try:
            status, body = self.client.get_working_dates()
        except Exception:
            if raise_on_error:
                raise
            return []
        if status >= 400:
            if not raise_on_error:
                return []
            raise DNSEAPIError(
                "get_working_dates failed",
                status=status,
                body=body,
                method="get_working_dates",
            )
        dates = (body or {}).get("workingDates") if isinstance(body, dict) else []
        return [str(d) for d in (dates or []) if d]

    def is_tradable(self, symbol: Optional[str] = None) -> bool:
        return self.get_limits(symbol).is_tradable

    # ------------------------------------------------------------------
    # Account / risk
    # ------------------------------------------------------------------
    def get_balances(self) -> JsonDict:
        status, body = self.client.get_balances(self.account_no)
        if status >= 400:
            raise DNSEAPIError("get_balances failed", status=status, body=body, method="get_balances")
        deriv = (body or {}).get("derivative") if isinstance(body, dict) else {}
        return {
            "raw": body,
            "derivative": deriv or {},
            "remain_secure": int((deriv or {}).get("remainSecure") or 0),
            "used_secure": int((deriv or {}).get("usedSecure") or 0),
            "pending_secure": int((deriv or {}).get("pendingSecure") or 0),
        }

    def get_loan_package_id(self, symbol: Optional[str] = None, *, refresh: bool = False) -> int:
        if self._loan_package_id is not None and not refresh:
            return int(self._loan_package_id)
        trading = self.trading_of(symbol)
        if not refresh and trading in self._loan_cache:
            return self._loan_cache[trading]
        status, body = self.client.get_loan_packages(
            self.account_no, MARKET_TYPE, symbol=trading
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_loan_packages(DERIVATIVE) failed",
                status=status,
                body=body,
                method="get_loan_package_id",
            )
        pkgs = (body or {}).get("loanPackages") if isinstance(body, dict) else []
        if not pkgs:
            raise OrderValidationError(f"No DERIVATIVE loan packages for {trading}")
        pkg_id = int(pkgs[0]["id"])
        self._loan_cache[trading] = pkg_id
        self._loan_package_id = pkg_id
        return pkg_id

    def get_ppse(
        self,
        symbol: Optional[str] = None,
        price: Optional[Union[int, float]] = None,
        *,
        loan_package_id: Optional[int] = None,
    ) -> JsonDict:
        resolved = self.resolve(symbol)
        px = float(price if price is not None else (self.get_last_price(symbol) or 0))
        lp = int(loan_package_id or self.get_loan_package_id(symbol))
        status, body = self.client.get_ppse(
            self.account_no,
            MARKET_TYPE,
            resolved.contract,
            px,
            lp,
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_ppse(DERIVATIVE) failed",
                status=status,
                body=body,
                method="get_ppse",
            )
        body = body or {}
        return {
            "symbol": resolved.contract,
            "trading": resolved.trading,
            "price": px,
            "loan_package_id": lp,
            "qmax_buy": int(body.get("qmaxBuy") or 0),
            "qmax_sell": int(body.get("qmaxSell") or 0),
            "pp0_buy": body.get("pp0Buy"),
            "pp0_sell": body.get("pp0Sell"),
            "raw": body,
        }

    def can_afford(
        self,
        side: str,
        quantity: int = 1,
        symbol: Optional[str] = None,
        price: Optional[Union[int, float]] = None,
    ) -> JsonDict:
        side = side.upper()
        ppse = self.get_ppse(symbol, price=price)
        qmax = ppse["qmax_buy"] if side == "NB" else ppse["qmax_sell"]
        ok = int(quantity) <= int(qmax)
        bal = self.get_balances()
        if self.risk.min_remain_secure and bal["remain_secure"] < self.risk.min_remain_secure:
            ok = False
        return {
            "ok": ok,
            "side": side,
            "quantity": int(quantity),
            "qmax": qmax,
            "ppse": ppse,
            "remain_secure": bal["remain_secure"],
        }

    def check_risk(
        self,
        side: str,
        quantity: int,
        symbol: Optional[str] = None,
        price: Optional[Union[int, float]] = None,
    ) -> List[str]:
        """Return list of blocking risk errors (empty = allowed)."""
        errors: List[str] = []
        qty = int(quantity)
        if qty <= 0:
            errors.append("quantity must be > 0")
        if qty > self.risk.max_quantity:
            errors.append(f"quantity {qty} > max_quantity {self.risk.max_quantity}")
        if qty % DERIVATIVE_LOT_SIZE != 0:
            errors.append(f"quantity {qty} not multiple of lot {DERIVATIVE_LOT_SIZE}")
        if not self.is_tradable(symbol):
            errors.append(f"symbol not tradable: {self.resolve(symbol).trading}")
        afford = self.can_afford(side, qty, symbol=symbol, price=price)
        if self.risk.require_affordable and not afford["ok"]:
            errors.append(
                f"insufficient purchasing power: qmax={afford['qmax']} "
                f"remainSecure={afford['remain_secure']}"
            )
        return errors

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def build_order(
        self,
        side: str,
        price: Union[int, float],
        quantity: Optional[int] = None,
        symbol: Optional[str] = None,
        *,
        order_type: str = "LO",
        check_ppse: bool = True,
    ) -> JsonDict:
        qty = int(quantity if quantity is not None else self.risk.default_quantity)
        return self.client.build_derivative_order(
            self.resolve(symbol).trading,
            side,
            price,
            qty,
            account_no=self.account_no,
            order_type=order_type,
            loan_package_id=self.get_loan_package_id(symbol),
            clamp_price=self.risk.clamp_price,
            check_ppse=check_ppse,
            order_symbol="contract",
        )

    def place(
        self,
        side: str,
        price: Union[int, float],
        quantity: Optional[int] = None,
        symbol: Optional[str] = None,
        *,
        order_type: str = "LO",
        check_risk: bool = True,
        obtain_token: bool = True,
    ) -> JsonDict:
        """
        Place a derivative order.

        ``symbol`` may be ``VN30F1M`` — contract code is applied automatically.
        Always ensures trading token via email OTP when missing.
        """
        side = side.upper()
        qty = int(quantity if quantity is not None else self.risk.default_quantity)
        resolved = self.resolve(symbol)

        if check_risk:
            blockers = self.check_risk(side, qty, symbol=symbol, price=price)
            if blockers and self.risk.require_affordable:
                raise OrderValidationError("; ".join(blockers))
            # Soft warnings path when require_affordable=False
            for b in blockers:
                self._emit("risk_warning", warning=b)

        if obtain_token:
            self.ensure_trading_token()
        token = self._require_token()

        result = self.client.place_derivative_order(
            resolved.trading,
            side,
            price,
            qty,
            trading_token=token,
            account_no=self.account_no,
            order_type=order_type,
            loan_package_id=self.get_loan_package_id(symbol),
            clamp_price=self.risk.clamp_price,
            check_ppse=True,
            allow_qmax_warning=self.risk.allow_qmax_warning or not self.risk.require_affordable,
            order_symbol="contract",
            dry_run=self.risk.dry_run,
        )
        self._emit(
            "place",
            side=side,
            symbol=resolved.contract,
            trading=resolved.trading,
            price=price,
            quantity=qty,
            order_id=result.get("order_id"),
            status=result.get("status"),
        )
        return result

    def buy(
        self,
        price: Union[int, float],
        quantity: Optional[int] = None,
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> JsonDict:
        return self.place("NB", price, quantity, symbol=symbol, **kwargs)

    def sell(
        self,
        price: Union[int, float],
        quantity: Optional[int] = None,
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> JsonDict:
        return self.place("NS", price, quantity, symbol=symbol, **kwargs)

    def modify(
        self,
        order_id: Union[str, int],
        *,
        price: Optional[Union[int, float]] = None,
        quantity: Optional[int] = None,
        symbol: Optional[str] = None,
    ) -> JsonDict:
        token = self._require_token()
        payload: JsonDict = {}
        if price is not None:
            meta = self.normalize_price(price, symbol=symbol)
            payload["price"] = float(meta["price"])
        if quantity is not None:
            payload["quantity"] = int(quantity)
        if not payload:
            raise ValueError("modify requires price and/or quantity")
        status, body = self.client.put_order(
            order_id,
            payload,
            trading_token=token,
            account_no=self.account_no,
            market_type=MARKET_TYPE,
            dry_run=self.risk.dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                f"put_order(DERIVATIVE) failed HTTP {status}",
                status=status,
                body=body,
                method="modify",
            )
        self._emit("modify", order_id=order_id, payload=payload, body=body)
        return {"status": status, "body": body, "payload": payload}

    def cancel(self, order_id: Union[str, int]) -> JsonDict:
        token = self._require_token()
        status, body = self.client.cancel_order(
            order_id,
            trading_token=token,
            account_no=self.account_no,
            market_type=MARKET_TYPE,
            dry_run=self.risk.dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                f"cancel_order(DERIVATIVE) failed HTTP {status}",
                status=status,
                body=body,
                method="cancel",
            )
        self._emit("cancel", order_id=order_id, body=body)
        return {"status": status, "body": body}

    def get_order(self, order_id: Union[str, int]) -> JsonDict:
        status, body = self.client.get_order_detail(
            order_id, account_no=self.account_no, market_type=MARKET_TYPE
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_order_detail failed",
                status=status,
                body=body,
                method="get_order",
            )
        return body if isinstance(body, dict) else {"raw": body}

    def get_orders(self, *, raise_on_error: bool = True) -> List[JsonDict]:
        status, body = self.client.get_orders(
            account_no=self.account_no, market_type=MARKET_TYPE
        )
        if status >= 400:
            if raise_on_error:
                raise DNSEAPIError(
                    "get_orders failed", status=status, body=body, method="get_orders"
                )
            logger.warning("get_orders soft-fail status=%s body=%s", status, body)
            return []
        return list((body or {}).get("orders") or [])

    def cancel_open_orders(
        self,
        symbol: Optional[str] = None,
        *,
        statuses: Optional[List[str]] = None,
    ) -> List[JsonDict]:
        """Cancel working orders (optionally filtered by symbol)."""
        open_like = {s.upper() for s in (statuses or ["Pending", "New", "PartiallyFilled", "Working"])}
        resolved = self.resolve(symbol) if symbol or self.default_symbol else None
        results: List[JsonDict] = []
        for order in self.get_orders():
            st = str(order.get("orderStatus") or "")
            if st.upper() not in {x.upper() for x in open_like} and st not in open_like:
                # Accept common DNSE statuses case-sensitively too.
                if st not in ("Pending", "New", "PartiallyFilled"):
                    continue
            if resolved and str(order.get("symbol")) not in {
                resolved.contract,
                resolved.trading,
            }:
                continue
            oid = order.get("id")
            if oid is None:
                continue
            try:
                results.append(self.cancel(oid))
            except DNSEAPIError as exc:
                results.append({"order_id": oid, "error": str(exc), "body": exc.body})
        return results

    def wait_order(
        self,
        order_id: Union[str, int],
        *,
        timeout: float = 30.0,
        poll: float = 0.8,
        terminal: Optional[List[str]] = None,
    ) -> JsonDict:
        """Poll order until terminal status or timeout."""
        done = set(terminal or ["Filled", "Cancelled", "Canceled", "Rejected", "Expired"])
        deadline = time.time() + timeout
        last: JsonDict = {}
        while time.time() < deadline:
            last = self.get_order(order_id)
            if str(last.get("orderStatus") or "") in done:
                return last
            time.sleep(poll)
        return last

    # ------------------------------------------------------------------
    # Positions
    # ------------------------------------------------------------------
    def get_positions(self, *, raise_on_error: bool = True) -> List[JsonDict]:
        status, body = self.client.get_positions(
            account_no=self.account_no, market_type=MARKET_TYPE
        )
        if status >= 400:
            if raise_on_error:
                raise DNSEAPIError(
                    "get_positions failed",
                    status=status,
                    body=body,
                    method="get_positions",
                )
            logger.warning("get_positions soft-fail status=%s body=%s", status, body)
            return []
        if isinstance(body, list):
            return list(body)
        if isinstance(body, dict):
            for key in ("positions", "data", "items"):
                if isinstance(body.get(key), list):
                    return list(body[key])
        return []

    def get_position(self, symbol: Optional[str] = None) -> Optional[JsonDict]:
        """First open position matching symbol (contract or trading)."""
        resolved = self.resolve(symbol)
        aliases = {resolved.contract, resolved.trading, resolved.symbol_type}
        for pos in self.get_positions():
            sym = str(pos.get("symbol") or pos.get("symbolType") or "")
            if sym in aliases:
                return pos
        return None

    def get_position_by_id(self, position_id: Union[str, int]) -> JsonDict:
        status, body = self.client.get_position_by_id(position_id, market_type=MARKET_TYPE)
        if status >= 400:
            raise DNSEAPIError(
                "get_position_by_id failed",
                status=status,
                body=body,
                method="get_position_by_id",
            )
        return body if isinstance(body, dict) else {"raw": body}

    def close_position(self, position_id: Union[str, int]) -> JsonDict:
        token = self._require_token()
        status, body = self.client.close_position(
            position_id,
            trading_token=token,
            market_type=MARKET_TYPE,
            dry_run=self.risk.dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                "close_position failed",
                status=status,
                body=body,
                method="close_position",
            )
        self._emit("close_position", position_id=position_id, body=body)
        return {"status": status, "body": body}

    def get_tp_sl_position(self, position_id: Union[str, int]) -> JsonDict:
        """GET exchange TP/SL config for a derivative deal/position."""
        status, body = self.client.get_pnl_configs_position(
            position_id, market_type=MARKET_TYPE
        )
        if status >= 400:
            raise DNSEAPIError(
                "get_tp_sl_position failed",
                status=status,
                body=body,
                method="get_tp_sl_position",
            )
        return body if isinstance(body, dict) else {"raw": body}

    def set_tp_sl_position(
        self,
        position_id: Union[str, int],
        *,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        stop_loss_delta: Optional[float] = None,
        take_profit_delta: Optional[float] = None,
        entry_price: Optional[float] = None,
        side: Optional[str] = None,
        take_profit_enabled: Optional[bool] = None,
        stop_loss_enabled: Optional[bool] = None,
        trailing_enabled: Optional[bool] = None,
        body: Optional[JsonDict] = None,
        obtain_token: bool = True,
        verify: bool = True,
        verify_retries: int = 5,
        verify_delay_sec: float = 0.35,
    ) -> JsonDict:
        """
        Set exchange-native TP/SL via ``POST .../pnl-configs``, then
        ``GET .../pnl-configs`` (get-pnl-configs-position) to confirm ACTIVE config.

        Token via email OTP when missing (``obtain_token=True`` default).
        Body uses nested OpenAPI schema (takeProfit/stopLoss objects).
        """
        if obtain_token:
            self.ensure_trading_token()
        token = self._require_token()
        status, resp = self.client.set_tp_sl_position(
            position_id,
            trading_token=token,
            market_type=MARKET_TYPE,
            stop_loss=stop_loss,
            take_profit=take_profit,
            stop_loss_delta_price=stop_loss_delta,
            take_profit_delta_price=take_profit_delta,
            entry_price=entry_price,
            side=side,
            take_profit_enabled=take_profit_enabled,
            stop_loss_enabled=stop_loss_enabled,
            trailing_enabled=trailing_enabled,
            body=body,
            verify=verify,
            verify_retries=verify_retries,
            verify_delay_sec=verify_delay_sec,
            dry_run=self.risk.dry_run,
        )
        if status >= 400:
            raise DNSEAPIError(
                "set_tp_sl_position failed",
                status=status,
                body=resp,
                method="set_tp_sl_position",
            )
        verified = True
        if isinstance(resp, dict) and "verified" in resp:
            verified = bool(resp.get("verified"))
        if verify and not verified:
            raise DNSEAPIError(
                "set_tp_sl_position verify failed",
                status=status,
                body=resp,
                method="set_tp_sl_position.verify",
            )
        self._emit(
            "set_tp_sl_position",
            position_id=position_id,
            verified=verified,
            body=resp,
        )
        out: JsonDict = {"status": status, "verified": verified}
        if isinstance(resp, dict) and "set" in resp:
            out["body"] = resp.get("set")
            out["config"] = resp.get("config")
            out["expected"] = resp.get("expected")
            out["verify_attempts"] = resp.get("verify_attempts")
        else:
            out["body"] = resp
        return out

    def flatten(self, symbol: Optional[str] = None) -> List[JsonDict]:
        """Close all derivative positions, optionally filtered by symbol."""
        results: List[JsonDict] = []
        resolved = self.resolve(symbol) if (symbol or self.default_symbol) else None
        for pos in self.get_positions():
            if resolved:
                sym = str(pos.get("symbol") or pos.get("symbolType") or "")
                if sym not in {resolved.contract, resolved.trading, resolved.symbol_type}:
                    continue
            pid = pos.get("id")
            if pid is None:
                continue
            try:
                results.append(self.close_position(pid))
            except DNSEAPIError as exc:
                results.append({"position_id": pid, "error": str(exc), "body": exc.body})
        return results

    # ------------------------------------------------------------------
    # Snapshot / bot helpers
    # ------------------------------------------------------------------
    def snapshot(self, symbol: Optional[str] = None) -> JsonDict:
        """One-shot state pack for dashboards / bot decision loops."""
        resolved = self.resolve(symbol)
        try:
            limits = self.get_limits(symbol)
            limits_d = limits.to_dict()
        except Exception as exc:
            limits_d = {"error": str(exc)}
        try:
            quote = self.get_quote(symbol)
        except Exception:
            quote = None
        try:
            trade = self.get_trade(symbol)
        except Exception:
            trade = None
        try:
            bal = self.get_balances()
        except Exception as exc:
            bal = {"remain_secure": 0, "error": str(exc)}
        try:
            last = self.get_last_price(symbol)
        except Exception:
            last = None
        try:
            ppse = self.get_ppse(symbol, price=last) if last is not None else {}
        except Exception as exc:
            ppse = {"error": str(exc)}
        session = self.get_session(raise_on_error=False)
        return {
            "resolved": resolved.to_dict(),
            "limits": limits_d,
            "quote": quote,
            "trade": trade,
            "last_price": last,
            "balances": bal,
            "ppse": ppse,
            "session": session,
            # Soft-fail: paper/live loops must not die when order book API flakes (400).
            "positions": self.get_positions(raise_on_error=False),
            "orders": self.get_orders(raise_on_error=False),
            "tick_size": DERIVATIVE_TICK_SIZE,
            "lot_size": DERIVATIVE_LOT_SIZE,
        }

    def market_order_price(
        self,
        side: str,
        symbol: Optional[str] = None,
        *,
        aggressive_ticks: int = 0,
    ) -> float:
        """
        Suggest LO price near the market.

        NB → ask (+ aggressive ticks), NS → bid (− aggressive ticks).
        """
        side = side.upper()
        quote = self.get_quote(symbol) or {}
        last = self.get_last_price(symbol) or 0.0
        tick = DERIVATIVE_TICK_SIZE
        if side == "NB":
            base = float(quote.get("ask") or last)
            raw = base + aggressive_ticks * tick
        else:
            base = float(quote.get("bid") or last)
            raw = base - aggressive_ticks * tick
        return float(self.normalize_price(raw, symbol=symbol)["price"])

    def passive_order_price(self, side: str, symbol: Optional[str] = None) -> float:
        """Far-from-market LO (floor for buy / ceiling for sell) — safe for API tests."""
        limits = self.get_limits(symbol)
        return float(limits.floor if side.upper() == "NB" else limits.ceiling)

    # ------------------------------------------------------------------
    # WebSocket helpers (symbol auto-resolve)
    # ------------------------------------------------------------------
    async def ws_connect(self, encoding: Optional[str] = None):
        return await self.client.ws_connect(encoding=encoding)

    async def ws_disconnect(self) -> None:
        await self.client.ws_disconnect()

    def _ws_symbols(
        self,
        symbols: Optional[List[str]],
        *,
        kind: str,
    ) -> List[str]:
        src = symbols or [self.default_symbol]
        out: List[str] = []
        for s in src:
            r = self.resolve(s)
            out.append(r.ohlc_symbol if kind == "ohlc" else r.contract)
        return out

    async def subscribe_quotes(
        self,
        symbols: Optional[List[str]] = None,
        on_quote: Optional[Callable] = None,
        board_id: str = BOARD_ID,
    ) -> None:
        await self.client.subscribe_quotes(
            self._ws_symbols(symbols, kind="quote"),
            on_quote=on_quote,
            board_id=board_id,
        )

    async def subscribe_trades(
        self,
        symbols: Optional[List[str]] = None,
        on_trade: Optional[Callable] = None,
        board_id: str = BOARD_ID,
    ) -> None:
        await self.client.subscribe_trades(
            self._ws_symbols(symbols, kind="trade"),
            on_trade=on_trade,
            board_id=board_id,
        )

    async def subscribe_ohlc(
        self,
        symbols: Optional[List[str]] = None,
        resolution: str = "1",
        on_ohlc: Optional[Callable] = None,
    ) -> None:
        await self.client.subscribe_ohlc(
            self._ws_symbols(symbols, kind="ohlc"),
            resolution=resolution,
            on_ohlc=on_ohlc,
        )

    async def subscribe_orders(self, on_order: Optional[Callable] = None) -> None:
        await self.client.subscribe_orders(on_order=on_order)

    async def subscribe_positions(self, on_position: Optional[Callable] = None) -> None:
        await self.client.subscribe_positions(on_position=on_position)

    async def subscribe_order_event(self, on_order_event: Optional[Callable] = None) -> None:
        await self.client.subscribe_order_event(on_order_event=on_order_event)

    async def subscribe_position_event(self, on_position_event: Optional[Callable] = None) -> None:
        await self.client.subscribe_position_event(on_position_event=on_position_event)
