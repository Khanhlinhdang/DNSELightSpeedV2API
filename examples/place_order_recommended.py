#!/usr/bin/env python3
"""
Recommended full stock order flow for DNSEClientV2.

Steps:
  1. Load account / balances / session
  2. Load secdef limits + normalize price/quantity to exchange tick & lot
  3. Resolve loan package + PPSE
  4. Send email OTP
  5. Read OTP from email (IMAP) or TRADING_OTP / prompt
  6. Create trading token
  7. Place order (optional; blocked by default if qmaxBuy=0)

Required .env for auto OTP email read:
  EMAIL_ADDRESS=you@gmail.com
  EMAIL_PASSWORD=app-password
  IMAP_HOST=imap.gmail.com
  IMAP_PORT=993

Optional:
  TRADING_OTP=123456          # skip IMAP if already have OTP
  TRADING_TOKEN=...           # skip OTP entirely
  PLACE_LIVE_ORDER=1          # actually post order
"""
from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dnse_auto_bot import DNSEAPIError, DNSEClientV2, OrderValidationError


def prompt_otp() -> str:
    return input("Nhap OTP nhan tu email DNSE: ").strip()


def main() -> int:
    client = DNSEClientV2()
    symbol = os.getenv("ORDER_SYMBOL", "HPG")
    side = os.getenv("ORDER_SIDE", "NB")
    # Accept display (22.55) or VND (22550)
    raw_price = float(os.getenv("ORDER_PRICE", "22.55"))
    raw_qty = int(os.getenv("ORDER_QTY", "100"))

    print("== 1) Account ==")
    status, accounts = client.get_accounts()
    print(status, accounts)
    account = client.default_account_no()
    print("account", account, "investor", client.investor_id())

    print("== 2) Balances / session ==")
    print(client.get_balances())
    print(client.get_trading_session("STX", "G1"))

    print("== 3) Limits + normalize price/qty ==")
    limits = client.get_order_limits(symbol, board_id="G1")
    print("limits", limits)
    price_meta = client.normalize_order_price(symbol, raw_price, board_id="G1", unit="auto")
    qty_meta = client.normalize_order_quantity(raw_qty)
    print("price_meta", price_meta)
    print("qty_meta", qty_meta)

    print("== 4) Build payload + PPSE ==")
    built = client.build_stock_order(
        symbol,
        side,
        raw_price,
        raw_qty,
        price_unit="auto",
        check_ppse=True,
    )
    print("payload", built["payload"])
    print("ppse", built["ppse"])
    print("warnings", built["warnings"])

    print("== 5-6) OTP + trading token ==")
    trading_token = os.getenv("TRADING_TOKEN")
    token_info = None
    if not trading_token:
        otp = os.getenv("TRADING_OTP")
        has_imap = bool(
            (os.getenv("EMAIL_ADDRESS") or os.getenv("IMAP_USER"))
            and (
                os.getenv("EMAIL_PASSWORD")
                or os.getenv("EMAIL_APP_PASSWORD")
                or os.getenv("IMAP_PASSWORD")
            )
        )
        try:
            if otp:
                token_info = client.obtain_trading_token(
                    otp=otp, send_otp=False, read_from_email=False
                )
            elif has_imap:
                token_info = client.obtain_trading_token(
                    send_otp=True, read_from_email=True, email_timeout=120
                )
            else:
                print("Chua co IMAP/.env EMAIL_*. Gui OTP va nhap tay...")
                status, body = client.send_email_otp()
                print("send_email_otp", status, body)
                otp = prompt_otp()
                token_info = client.obtain_trading_token(
                    otp=otp, send_otp=False, read_from_email=False
                )
            trading_token = token_info["trading_token"]
            print("token_status", token_info["token_status"])
            print("trading_token acquired (hidden)")
        except (DNSEAPIError, TimeoutError, RuntimeError) as exc:
            print("OTP/token failed:", exc)
            return 1

    print("== 7) Place order ==")
    if os.getenv("PLACE_LIVE_ORDER", "").lower() not in ("1", "true", "yes"):
        print("PLACE_LIVE_ORDER not set -> dry_run only")
        result = client.place_stock_order(
            symbol,
            side,
            raw_price,
            raw_qty,
            trading_token=trading_token,
            price_unit="auto",
            allow_qmax_warning=True,
            dry_run=True,
        )
        print("dry_run payload", result["built"]["payload"])
        return 0

    try:
        result = client.place_stock_order(
            symbol,
            side,
            raw_price,
            raw_qty,
            trading_token=trading_token,
            price_unit="auto",
            allow_qmax_warning=True,
        )
        print("place status", result["status"], result["body"])
        return 0 if result["status"] < 400 else 1
    except (OrderValidationError, DNSEAPIError) as exc:
        print("place failed:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
