#!/usr/bin/env python3
"""
Order precision helpers + email OTP reader for DNSE stock orders.

Price units (verified live + DNSE docs):
- Market data / secdef: display price in nghìn đồng (HPG 22.55)
- Order / PPSE API: VND đồng (HPG 22550)

HOSE stock tick (VND), used for STO/HOSE equities:
- < 10_000 → 10
- < 50_000 → 50
- >= 50_000 → 100

Quantity lot for continuous board (G1) stocks: 100.
"""
from __future__ import annotations

import email
import imaplib
import os
import re
import time
from dataclasses import asdict, dataclass
from email.header import decode_header
from typing import Any, Dict, List, Optional, Tuple, Union


class OrderValidationError(ValueError):
    """Raised when price/quantity violate exchange precision or band rules."""


@dataclass
class OrderLimits:
    symbol: str
    board_id: str
    market_id: str
    basic_price_display: float
    ceiling_display: float
    floor_display: float
    basic_price_vnd: int
    ceiling_vnd: int
    floor_vnd: int
    tick_size_vnd: int
    lot_size: int = 100
    security_status: str = ""
    admin_status: str = ""
    trading_method_status: str = ""
    trading_sanction_status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def is_tradable(self) -> bool:
        status = (self.security_status or "").upper().strip()
        sanction = (self.trading_sanction_status or "").upper().strip()
        method = (self.trading_method_status or "").upper().strip()
        # Exact halt states only — do NOT substring-match (NO_HALT contains "HALT").
        if status in {"HALT", "HALTED"}:
            return False
        if sanction in {"SUS", "SUSPENDED"}:
            return False
        # New/untradable method codes observed on halted UPCOM names.
        if method in {"NWE"} and sanction in {"SUS", "TFR"}:
            return False
        return True

    @property
    def tradability_warnings(self) -> List[str]:
        notes: List[str] = []
        admin = (self.admin_status or "").upper()
        sanction = (self.trading_sanction_status or "").upper()
        if admin in {"WFR", "WOV", "RES"}:
            notes.append(f"admin_status={admin}")
        if sanction in {"TFR"}:
            notes.append(f"sanction={sanction} (transfer/restriction flag)")
        return notes


def stock_tick_size_vnd(price_vnd: Union[int, float]) -> int:
    """HOSE equity tick size in VND for a given absolute price."""
    p = float(price_vnd)
    if p < 10_000:
        return 10
    if p < 50_000:
        return 50
    return 100


def to_vnd_price(price: Union[int, float], unit: str = "auto") -> int:
    """
    Convert input price to order API VND.

    unit:
      - ``vnd``: already đồng (22550)
      - ``display``: nghìn đồng from market data (22.55)
      - ``auto``: values < 1000 treated as display, else VND
    """
    unit = (unit or "auto").lower()
    value = float(price)
    if unit == "display":
        return int(round(value * 1000))
    if unit == "vnd":
        return int(round(value))
    # auto
    if abs(value) < 1000:
        return int(round(value * 1000))
    return int(round(value))


def from_vnd_to_display(price_vnd: Union[int, float]) -> float:
    return round(float(price_vnd) / 1000.0, 6)


def round_to_tick(price_vnd: Union[int, float], tick: Optional[int] = None, mode: str = "nearest") -> int:
    """
    Align price to tick.

    mode: nearest | down | up
    """
    p = float(price_vnd)
    tick = int(tick or stock_tick_size_vnd(p))
    if tick <= 0:
        raise OrderValidationError(f"Invalid tick size: {tick}")
    ratio = p / tick
    if mode == "down":
        stepped = int(ratio) * tick
    elif mode == "up":
        import math

        stepped = int(math.ceil(ratio - 1e-12)) * tick
    else:
        stepped = int(round(ratio)) * tick
    # Re-evaluate tick after rounding (boundary cases around 10k/50k)
    tick2 = stock_tick_size_vnd(stepped)
    if tick2 != tick:
        return round_to_tick(stepped, tick2, mode=mode)
    return int(stepped)


def round_quantity_to_lot(quantity: Union[int, float], lot_size: int = 100, mode: str = "down") -> int:
    q = int(quantity)
    if lot_size <= 0:
        raise OrderValidationError(f"Invalid lot size: {lot_size}")
    if mode == "up" and q % lot_size:
        return ((q // lot_size) + 1) * lot_size
    if mode == "nearest":
        return int(round(q / lot_size)) * lot_size
    return (q // lot_size) * lot_size


def normalize_stock_order_price(
    price: Union[int, float],
    *,
    unit: str = "auto",
    floor_vnd: Optional[int] = None,
    ceiling_vnd: Optional[int] = None,
    clamp: bool = True,
    mode: str = "nearest",
) -> Dict[str, Any]:
    """
    Normalize price for STOCK LO orders.

    Returns dict with original, vnd, display, tick, adjustments.
    """
    raw_vnd = to_vnd_price(price, unit=unit)
    tick = stock_tick_size_vnd(raw_vnd)
    aligned = round_to_tick(raw_vnd, tick, mode=mode)
    notes: List[str] = []
    if aligned != raw_vnd:
        notes.append(f"price aligned to tick {tick}: {raw_vnd} -> {aligned}")

    if floor_vnd is not None and aligned < floor_vnd:
        if not clamp:
            raise OrderValidationError(
                f"Price {aligned} < floor {floor_vnd} (INVALID / "
                "PRICE_MUST_GREATER_THAN_OR_EQUAL_TO_FLOOR_PRICE)"
            )
        aligned = round_to_tick(floor_vnd, stock_tick_size_vnd(floor_vnd), mode="up")
        notes.append(f"clamped up to floor band: {aligned}")
    if ceiling_vnd is not None and aligned > ceiling_vnd:
        if not clamp:
            raise OrderValidationError(
                f"Price {aligned} > ceiling {ceiling_vnd} (INVALID / "
                "PRICE_MUST_LESS_THAN_OR_EQUAL_TO_CEILING_PRICE)"
            )
        aligned = round_to_tick(ceiling_vnd, stock_tick_size_vnd(ceiling_vnd), mode="down")
        notes.append(f"clamped down to ceiling band: {aligned}")

    final_tick = stock_tick_size_vnd(aligned)
    if aligned % final_tick != 0:
        raise OrderValidationError(f"Price {aligned} not multiple of tick {final_tick} (INVALID_PRICE_LOT)")

    return {
        "input": price,
        "unit": unit,
        "price_vnd": int(aligned),
        "price_display": from_vnd_to_display(aligned),
        "tick_size_vnd": final_tick,
        "notes": notes,
    }


def normalize_stock_order_quantity(
    quantity: Union[int, float],
    *,
    lot_size: int = 100,
    mode: str = "down",
    allow_zero: bool = False,
) -> Dict[str, Any]:
    raw = int(quantity)
    aligned = round_quantity_to_lot(raw, lot_size=lot_size, mode=mode)
    notes: List[str] = []
    if aligned != raw:
        notes.append(f"quantity aligned to lot {lot_size}: {raw} -> {aligned}")
    if aligned <= 0 and not allow_zero:
        raise OrderValidationError(
            f"Quantity {aligned} invalid after lot alignment (INVALID_QUANTITY_LOT); "
            f"input={raw}, lot={lot_size}"
        )
    if aligned % lot_size != 0:
        raise OrderValidationError(f"Quantity {aligned} not multiple of lot {lot_size}")
    return {
        "input": quantity,
        "quantity": int(aligned),
        "lot_size": lot_size,
        "notes": notes,
    }


def limits_from_secdef(secdef_rows: Any, board_id: str = "G1") -> OrderLimits:
    if isinstance(secdef_rows, dict):
        rows = secdef_rows.get("data") or secdef_rows.get("securityDefinitions") or [secdef_rows]
    else:
        rows = list(secdef_rows or [])
    if not rows:
        raise OrderValidationError("Empty security definition")
    row = next((r for r in rows if str(r.get("boardId")) == str(board_id)), rows[0])
    basic = float(row["basicPrice"])
    ceiling = float(row["ceilingPrice"])
    floor = float(row["floorPrice"])
    basic_vnd = to_vnd_price(basic, unit="display")
    return OrderLimits(
        symbol=str(row.get("symbol")),
        board_id=str(row.get("boardId")),
        market_id=str(row.get("marketId") or ""),
        basic_price_display=basic,
        ceiling_display=ceiling,
        floor_display=floor,
        basic_price_vnd=basic_vnd,
        ceiling_vnd=to_vnd_price(ceiling, unit="display"),
        floor_vnd=to_vnd_price(floor, unit="display"),
        tick_size_vnd=stock_tick_size_vnd(basic_vnd),
        lot_size=100,
        security_status=str(row.get("securityStatus") or ""),
        admin_status=str(row.get("symbolAdminStatusCode") or ""),
        trading_method_status=str(row.get("symbolTradingMethodStatusCode") or ""),
        trading_sanction_status=str(row.get("symbolTradingSanctionStatusCode") or ""),
    )


# ---------------------------------------------------------------------------
# Derivative (index futures) precision — prices are index points, not VND.
# Verified live: VN30F1M / 41I1G8000 tick 0.1, quantity lot 1.
# ---------------------------------------------------------------------------

DERIVATIVE_TICK_SIZE = 0.1
DERIVATIVE_LOT_SIZE = 1


@dataclass
class DerivativeOrderLimits:
    """Band / tick / lot for DNSE index futures (DVX / FIO)."""

    symbol: str
    symbol_type: str
    board_id: str
    market_id: str
    basic_price: float
    ceiling: float
    floor: float
    tick_size: float = DERIVATIVE_TICK_SIZE
    lot_size: int = DERIVATIVE_LOT_SIZE
    security_status: str = ""
    admin_status: str = ""
    trading_method_status: str = ""
    trading_sanction_status: str = ""
    final_trade_date: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def is_tradable(self) -> bool:
        status = (self.security_status or "").upper().strip()
        sanction = (self.trading_sanction_status or "").upper().strip()
        if status in {"HALT", "HALTED"}:
            return False
        if sanction in {"SUS", "SUSPENDED"}:
            return False
        return True


def round_to_derivative_tick(
    price: Union[int, float],
    tick: float = DERIVATIVE_TICK_SIZE,
    mode: str = "nearest",
) -> float:
    """Align futures price (index points) to tick, e.g. 0.1."""
    import math

    p = float(price)
    tick = float(tick)
    if tick <= 0:
        raise OrderValidationError(f"Invalid derivative tick: {tick}")
    steps = p / tick
    if mode == "down":
        stepped = math.floor(steps + 1e-12) * tick
    elif mode == "up":
        stepped = math.ceil(steps - 1e-12) * tick
    else:
        stepped = round(steps) * tick
    # Keep one decimal for 0.1 tick (avoid 1920.3000000001).
    decimals = max(0, len(str(tick).rstrip("0").split(".")[-1]) if "." in str(tick) else 0)
    return round(stepped, decimals or 1)


def normalize_derivative_order_price(
    price: Union[int, float],
    *,
    floor: Optional[float] = None,
    ceiling: Optional[float] = None,
    tick: float = DERIVATIVE_TICK_SIZE,
    clamp: bool = True,
    mode: str = "nearest",
) -> Dict[str, Any]:
    """Normalize LO price for DERIVATIVE orders (index points)."""
    raw = float(price)
    aligned = round_to_derivative_tick(raw, tick=tick, mode=mode)
    notes: List[str] = []
    if aligned != raw:
        notes.append(f"price aligned to tick {tick}: {raw} -> {aligned}")

    if floor is not None and aligned < float(floor):
        if not clamp:
            raise OrderValidationError(
                f"Price {aligned} < floor {floor} (PRICE_MUST_GREATER_THAN_OR_EQUAL_TO_FLOOR_PRICE)"
            )
        aligned = round_to_derivative_tick(float(floor), tick=tick, mode="up")
        notes.append(f"clamped up to floor band: {aligned}")
    if ceiling is not None and aligned > float(ceiling):
        if not clamp:
            raise OrderValidationError(
                f"Price {aligned} > ceiling {ceiling} (PRICE_MUST_LESS_THAN_OR_EQUAL_TO_CEILING_PRICE)"
            )
        aligned = round_to_derivative_tick(float(ceiling), tick=tick, mode="down")
        notes.append(f"clamped down to ceiling band: {aligned}")

    # Exact tick multiple check in integer space.
    scaled = round(aligned / tick)
    if abs(aligned - scaled * tick) > 1e-9:
        raise OrderValidationError(f"Price {aligned} not multiple of tick {tick} (INVALID_PRICE_LOT)")

    return {
        "input": price,
        "price": float(aligned),
        "tick_size": float(tick),
        "notes": notes,
    }


def limits_from_derivative_secdef(
    secdef_rows: Any,
    *,
    board_id: str = "G1",
    symbol_type: str = "",
    tick: float = DERIVATIVE_TICK_SIZE,
    lot_size: int = DERIVATIVE_LOT_SIZE,
) -> DerivativeOrderLimits:
    if isinstance(secdef_rows, dict):
        rows = secdef_rows.get("data") or secdef_rows.get("securityDefinitions") or [secdef_rows]
    else:
        rows = list(secdef_rows or [])
    if not rows:
        raise OrderValidationError("Empty derivative security definition")
    row = next((r for r in rows if str(r.get("boardId")) == str(board_id)), rows[0])
    return DerivativeOrderLimits(
        symbol=str(row.get("symbol")),
        symbol_type=symbol_type or str(row.get("symbol") or ""),
        board_id=str(row.get("boardId")),
        market_id=str(row.get("marketId") or ""),
        basic_price=float(row["basicPrice"]),
        ceiling=float(row["ceilingPrice"]),
        floor=float(row["floorPrice"]),
        tick_size=float(tick),
        lot_size=int(lot_size),
        security_status=str(row.get("securityStatus") or ""),
        admin_status=str(row.get("symbolAdminStatusCode") or ""),
        trading_method_status=str(row.get("symbolTradingMethodStatusCode") or ""),
        trading_sanction_status=str(row.get("symbolTradingSanctionStatusCode") or ""),
        final_trade_date=str(row.get("finalTradeDate") or ""),
    )


_OTP_REGEXES = [
    # DNSE email body: "... của Quý khách là:\n\n015331\n\nMã OTP có hiệu lực..."
    re.compile(r"(?:OTP|otp|là)\s*[:：]?\s*(?:\r?\n)+\s*([0-9]{6})\b"),
    re.compile(r"Mã\s*OTP[^0-9]{0,40}([0-9]{6})", re.I),
    # ASCII / SMS-style: "Ma OTP DNSE cua ban la 123456..."
    re.compile(r"(?:Ma|Mã)\s*OTP[^0-9]{0,60}([0-9]{6})", re.I),
    re.compile(r"(?:la|là)\s+([0-9]{6})\b", re.I),
    re.compile(r"OTP[:\s]*([0-9]{6})", re.I),
]


def extract_otp_from_text(text: str) -> Optional[str]:
    if not text:
        return None
    # Prefer plain-text lines that are exactly 6 digits (DNSE format).
    for line in text.replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if re.fullmatch(r"[0-9]{6}", stripped):
            return stripped
    for pattern in _OTP_REGEXES:
        match = pattern.search(text)
        if match:
            code = match.group(1)
            # Ignore HTML/CSS color fragments like #000000
            start = match.start(1)
            if start > 0 and text[start - 1] == "#":
                continue
            return code
    return None


def _decode_mime_header(value: str) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out)


def _message_text(msg: email.message.Message) -> str:
    chunks: List[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                chunks.append(payload.decode(charset, errors="replace"))
    else:
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        chunks.append(payload.decode(charset, errors="replace"))
    return "\n".join(chunks)


def read_email_otp(
    *,
    host: Optional[str] = None,
    port: Optional[int] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    mailbox: str = "INBOX",
    sender_contains: str = "dnse.com",
    subject_contains: str = "OTP",
    timeout: float = 90.0,
    poll_interval: float = 3.0,
    unseen_only: bool = False,
    after_ts: Optional[float] = None,
) -> str:
    """
    Poll IMAP mailbox for DNSE OTP email and return 6-digit code.

    Env defaults:
      EMAIL_ADDRESS / IMAP_USER
      EMAIL_PASSWORD / IMAP_PASSWORD / EMAIL_APP_PASSWORD
      IMAP_HOST (default imap.gmail.com)
      IMAP_PORT (default 993)

    Args:
        sender_contains: Require sender to include this (default ``dnse.com``).
        subject_contains: Require subject to include this (default ``OTP``).
        after_ts: Only accept emails with Date >= this unix timestamp.
        unseen_only: If True, only UNSEEN; default False so just-arrived mail is still found.
    """
    host = host or os.getenv("IMAP_HOST") or "imap.gmail.com"
    port = int(port or os.getenv("IMAP_PORT") or 993)
    username = username or os.getenv("EMAIL_ADDRESS") or os.getenv("IMAP_USER")
    password = (
        password
        or os.getenv("EMAIL_PASSWORD")
        or os.getenv("EMAIL_APP_PASSWORD")
        or os.getenv("IMAP_PASSWORD")
    )
    if not username or not password:
        raise RuntimeError(
            "Email IMAP credentials missing. Set EMAIL_ADDRESS and "
            "EMAIL_PASSWORD (or EMAIL_APP_PASSWORD) in .env to auto-read OTP."
        )
    # Gmail app passwords are often copied with spaces.
    password = password.replace(" ", "")

    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        client = None
        try:
            client = imaplib.IMAP4_SSL(host, port)
            client.login(username, password)
            client.select(mailbox)
            criteria = ["(UNSEEN)"] if unseen_only else ["(ALL)"]
            status, data = client.search(None, *criteria)
            if status != "OK":
                raise RuntimeError(f"IMAP search failed: {status}")
            ids = data[0].split()
            # newest first
            for mail_id in reversed(ids[-40:]):
                status, msg_data = client.fetch(mail_id, "(RFC822)")
                if status != "OK" or not msg_data or not msg_data[0]:
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                sender = _decode_mime_header(msg.get("From", ""))
                subject = _decode_mime_header(msg.get("Subject", ""))
                if sender_contains and sender_contains.lower() not in sender.lower():
                    continue
                if subject_contains and subject_contains.lower() not in subject.lower():
                    continue
                if after_ts is not None:
                    date_hdr = msg.get("Date")
                    try:
                        from email.utils import parsedate_to_datetime

                        msg_dt = parsedate_to_datetime(date_hdr)
                        msg_ts = msg_dt.timestamp()
                        # allow small clock skew
                        if msg_ts + 5 < after_ts:
                            continue
                    except Exception:
                        pass
                body = _message_text(msg)
                otp = extract_otp_from_text(f"{subject}\n{body}")
                if otp:
                    try:
                        client.store(mail_id, "+FLAGS", "\\Seen")
                    except Exception:
                        pass
                    client.logout()
                    return otp
            client.logout()
        except Exception as exc:
            last_error = exc
            if client is not None:
                try:
                    client.logout()
                except Exception:
                    pass
        time.sleep(poll_interval)

    detail = f" last_error={last_error}" if last_error else ""
    raise TimeoutError(f"OTP email not found within {timeout}s.{detail}")


def resolve_otp(
    otp: Optional[str] = None,
    *,
    send_time: Optional[float] = None,
    wait_email: bool = True,
    timeout: float = 90.0,
) -> str:
    """
    Resolve OTP from explicit value, env TRADING_OTP, or IMAP email.
    """
    if otp:
        return str(otp).strip()
    env_otp = os.getenv("TRADING_OTP") or os.getenv("DNSE_OTP")
    if env_otp:
        return env_otp.strip()
    if wait_email:
        # ensure we don't read a pre-send mail too early; tiny delay
        if send_time is not None:
            elapsed = time.time() - send_time
            if elapsed < 2:
                time.sleep(2 - elapsed)
        return read_email_otp(timeout=timeout, after_ts=send_time)
    raise RuntimeError("OTP not provided. Pass otp=, set TRADING_OTP, or configure IMAP email.")
