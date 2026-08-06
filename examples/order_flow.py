#!/usr/bin/env python3
"""Test order precision + recommended order flow pieces."""
from __future__ import annotations

import json
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dnse_auto_bot import DNSEAPIError, DNSEClientV2, OrderValidationError
from dnse_auto_bot.sdk.order_utils import extract_otp_from_text, stock_tick_size_vnd, to_vnd_price


def main() -> int:
    client = DNSEClientV2()
    results = []

    def ok(name, detail, data=None):
        results.append({"name": name, "ok": True, "detail": detail, "data": data})
        print(f"[PASS] {name}: {detail}")

    def fail(name, detail, data=None):
        results.append({"name": name, "ok": False, "detail": detail, "data": data})
        print(f"[FAIL] {name}: {detail}")

    # --- precision unit conversion ---
    assert to_vnd_price(22.55, "display") == 22550
    assert to_vnd_price(22550, "vnd") == 22550
    assert to_vnd_price(22.55, "auto") == 22550
    assert stock_tick_size_vnd(7200) == 10
    assert stock_tick_size_vnd(22550) == 50
    assert stock_tick_size_vnd(60300) == 100
    ok("tick_rules", "HOSE tick bands verified")

    # Live quote prices must align after *1000
    for sym in ["HPG", "AAA", "SSI", "SHB", "VNM", "FPT", "VIC"]:
        limits = client.get_order_limits(sym)
        _, quote = client.get_latest_quote(sym, board_id="G1")
        q = (quote or {}).get("quotes") or []
        if not q:
            fail(f"quote_align_{sym}", "no quote")
            continue
        for side in ("bid", "offer"):
            levels = q[0].get(side) or []
            if not levels:
                continue
            display = levels[0]["price"]
            vnd = to_vnd_price(display, "display")
            tick = stock_tick_size_vnd(vnd)
            if vnd % tick != 0:
                fail(f"quote_align_{sym}_{side}", f"{display}->{vnd} not % {tick}")
            else:
                ok(f"quote_align_{sym}_{side}", f"{display} -> {vnd} tick={tick}")

    # normalize odd price
    meta = client.normalize_order_price("HPG", 22551, unit="vnd")
    if meta["price_vnd"] % 50 == 0:
        ok("normalize_odd_tick", f"22551 -> {meta['price_vnd']}", meta)
    else:
        fail("normalize_odd_tick", str(meta))

    meta2 = client.normalize_order_price("HPG", 22.55, unit="display")
    ok("normalize_display", f"22.55 -> {meta2['price_vnd']}", meta2)

    try:
        client.normalize_order_quantity(10)
        fail("lot_reject_10", "expected error")
    except OrderValidationError as exc:
        ok("lot_reject_10", str(exc))

    qmeta = client.normalize_order_quantity(150)
    if qmeta["quantity"] == 100:
        ok("lot_round_150", str(qmeta))
    else:
        fail("lot_round_150", str(qmeta))

    # build order (account has 0 cash => qmax warning)
    try:
        built = client.build_stock_order("HPG", "NB", 22.55, 100, price_unit="display")
        ok(
            "build_stock_order",
            f"payload={built['payload']} warnings={built['warnings']}",
            {"payload": built["payload"], "warnings": built["warnings"], "ppse": built["ppse"]},
        )
    except OrderValidationError as exc:
        # expected when qmax=0 and we treat warning as hard? currently only warns
        fail("build_stock_order", str(exc))

    # OTP extract helper
    sample = "Ma OTP DNSE cua ban la 123456. Het han sau 5 phut."
    if extract_otp_from_text(sample) == "123456":
        ok("extract_otp_from_text", "123456")
    else:
        fail("extract_otp_from_text", sample)

    # IMAP credential presence
    has_imap = bool(
        (os.getenv("EMAIL_ADDRESS") or os.getenv("IMAP_USER"))
        and (os.getenv("EMAIL_PASSWORD") or os.getenv("EMAIL_APP_PASSWORD") or os.getenv("IMAP_PASSWORD"))
    )
    ok("imap_config", f"configured={has_imap}")

    # Full obtain token if possible
    if os.getenv("TRADING_OTP"):
        try:
            # do not resend if token-only mode
            info = client.obtain_trading_token(
                otp=os.getenv("TRADING_OTP"),
                send_otp=False,
                read_from_email=False,
            )
            ok("obtain_trading_token_from_env", "got token", {"token_status": info["token_status"]})
            trading_token = info["trading_token"]
        except DNSEAPIError as exc:
            fail("obtain_trading_token_from_env", str(exc), {"body": exc.body})
            trading_token = None
    elif has_imap and os.getenv("RUN_LIVE_ORDER_FLOW", "").lower() in ("1", "true", "yes"):
        try:
            info = client.obtain_trading_token(send_otp=True, read_from_email=True, email_timeout=120)
            ok("obtain_trading_token_email", "got token via IMAP", {"token_status": info["token_status"]})
            trading_token = info["trading_token"]
        except Exception as exc:
            fail("obtain_trading_token_email", f"{type(exc).__name__}: {exc}")
            trading_token = None
    else:
        ok(
            "obtain_trading_token_skip",
            "skipped (set TRADING_OTP or EMAIL_* + RUN_LIVE_ORDER_FLOW=1)",
        )
        trading_token = os.getenv("TRADING_TOKEN")

    if trading_token:
        try:
            result = client.place_stock_order(
                "HPG",
                "NB",
                22.55,
                100,
                trading_token=trading_token,
                price_unit="display",
                allow_qmax_warning=True,
            )
            ok(
                "place_stock_order",
                f"HTTP {result['status']}",
                {"body": result["body"], "payload": result["built"]["payload"], "warnings": result["warnings"]},
            )
        except Exception as exc:
            fail("place_stock_order", f"{type(exc).__name__}: {exc}")
    else:
        # still exercise dry_run path of place with fake token after build
        try:
            result = client.place_stock_order(
                "HPG",
                "NB",
                22.55,
                100,
                trading_token="dry-token",
                price_unit="display",
                allow_qmax_warning=True,
                dry_run=True,
            )
            ok("place_stock_order_dry_run", f"status={result['status']}", result["built"]["payload"])
        except Exception as exc:
            fail("place_stock_order_dry_run", str(exc))

        # live post with invalid token to confirm endpoint + payload shape accepted past local checks
        built = client.build_stock_order("HPG", "NB", 22.55, 100, price_unit="display")
        status, body = client.post_order(built["payload"], trading_token="invalid")
        if status == 400 and isinstance(body, dict) and body.get("code") == "INVALID_TRADING_TOKEN":
            ok("post_order_payload_accepted", f"token rejected as expected; payload={built['payload']}", body)
        else:
            fail("post_order_payload_accepted", f"HTTP {status}", body)

    out = Path(__file__).with_name("order_flow_results.json")
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    passed = sum(1 for r in results if r["ok"])
    failed = sum(1 for r in results if not r["ok"])
    print(f"DONE {passed} passed / {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
