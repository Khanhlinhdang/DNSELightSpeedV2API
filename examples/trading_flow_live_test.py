#!/usr/bin/env python3
"""
Live trading workflow tests with minimal notional (~100 * floor of a cheap stock).

Covers:
- balances / ppse / loan packages / limits
- place / get detail / modify / cancel
- intentional bad-argument error matrix
- close_position constraints
"""
from __future__ import annotations

import json
import os
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from dnse_auto_bot import DNSEAPIError, DNSEClientV2, OrderValidationError

RESULTS: list[dict] = []


def log(name: str, ok: bool, detail, **extra):
    entry = {"name": name, "ok": ok, "detail": detail, **extra}
    RESULTS.append(entry)
    flag = "PASS" if ok else "FAIL"
    print(f"[{flag}] {name}: {detail}")


def mask(s: str) -> str:
    s = str(s)
    if len(s) <= 6:
        return "***"
    return "*" * (len(s) - 4) + s[-4:]


def main() -> int:
    client = DNSEClientV2(raise_on_error=False)
    symbol = "HQC"
    qty = 100

    # ---------- balances / account ----------
    st, bal = client.get_balances()
    log("get_balances", st == 200, f"HTTP {st}", body=bal)
    cash = int((bal or {}).get("stock", {}).get("availableCash") or 0)
    log("availableCash", cash >= 100000, f"cash={cash}")

    limits = client.get_order_limits(symbol)
    floor = limits.floor_vnd
    ceil = limits.ceiling_vnd
    basic = limits.basic_price_vnd
    log("get_order_limits", True, limits.to_dict())

    st, loans = client.get_loan_packages(symbol=symbol)
    pkgs = (loans or {}).get("loanPackages") or []
    log("get_loan_packages", st == 200 and bool(pkgs), f"HTTP {st} n={len(pkgs)}", body=loans)
    lp = pkgs[0]["id"] if pkgs else None

    st, ppse = client.get_ppse(symbol=symbol, price=floor, loan_package_id=lp)
    qmax = int((ppse or {}).get("qmaxBuy") or 0)
    log("get_ppse", st == 200 and qmax >= qty, f"HTTP {st} qmaxBuy={qmax} price={floor}", body=ppse)

    # ---------- error matrix (no token / bad args) ----------
    print("\n=== ERROR MATRIX ===\n")

    # bad loan package
    st, body = client.get_ppse(symbol=symbol, price=floor, loan_package_id=1)
    log(
        "err_ppse_bad_loan",
        st >= 400,
        f"HTTP {st} code={isinstance(body, dict) and body.get('code')}",
        body=body,
    )

    # price below floor via normalize clamp off
    try:
        client.normalize_order_price(symbol, floor - 50, unit="vnd", clamp=False)
        log("err_price_below_floor_local", False, "expected OrderValidationError")
    except OrderValidationError as exc:
        log("err_price_below_floor_local", True, str(exc))

    # bad lot
    try:
        client.normalize_order_quantity(10)
        log("err_bad_lot_local", False, "expected error")
    except OrderValidationError as exc:
        log("err_bad_lot_local", True, str(exc))

    # empty secdef symbol
    try:
        client.get_order_limits("NOTEXISTXYZ")
        log("err_secdef_missing", False, "expected error")
    except (OrderValidationError, DNSEAPIError) as exc:
        log("err_secdef_missing", True, f"{type(exc).__name__}: {exc}")

    # Resolve path without token (place_stock_order auto-obtains via email OTP when configured)
    prev_env_tok = os.environ.pop("TRADING_TOKEN", None)
    client.clear_trading_token()
    try:
        client._resolve_trading_token()
        log("err_place_no_token", False, "expected ValueError")
    except ValueError as exc:
        log("err_place_no_token", True, str(exc))
    finally:
        if prev_env_tok is not None:
            os.environ["TRADING_TOKEN"] = prev_env_tok

    # place with bad token
    built = client.build_stock_order(symbol, "NB", floor, qty, price_unit="vnd", loan_package_id=lp)
    st, body = client.post_order(built["payload"], trading_token="invalid-token")
    log(
        "err_post_bad_token",
        st == 400 and isinstance(body, dict) and body.get("code") == "INVALID_TRADING_TOKEN",
        f"HTTP {st} {body}",
        body=body,
    )

    # bad side in build
    try:
        client.build_stock_order(symbol, "BUY", floor, qty, price_unit="vnd")
        log("err_bad_side", False, "expected error")
    except OrderValidationError as exc:
        log("err_bad_side", True, str(exc))

    # halt symbol local guard (ITA observed HALT+SUS)
    try:
        client.build_stock_order("ITA", "NB", 1400, 100, price_unit="vnd")
        log("err_halted_symbol_local", False, "expected OrderValidationError for ITA halt")
    except OrderValidationError as exc:
        log(
            "err_halted_symbol_local",
            ("HALT" in str(exc).upper()) or ("not tradable" in str(exc).lower()),
            str(exc),
        )

    # close_position stock unsupported
    st, body = client.close_position("1", trading_token="x", market_type="STOCK")
    log(
        "err_close_position_stock",
        st >= 400,
        f"HTTP {st} {body}",
        body=body,
    )

    # order detail missing
    st, body = client.get_order_detail("99999999")
    log(
        "err_order_detail_missing",
        st >= 400,
        f"HTTP {st} {body}",
        body=body,
    )

    # put/cancel missing order with bad token first
    st, body = client.put_order("99999999", {"price": floor, "quantity": qty}, trading_token="bad")
    log("err_put_bad_token", st >= 400, f"HTTP {st} {body}", body=body)
    st, body = client.cancel_order("99999999", trading_token="bad")
    log("err_cancel_bad_token", st >= 400, f"HTTP {st} {body}", body=body)

    # ---------- obtain token + happy path ----------
    print("\n=== LIVE ORDER FLOW (tiny HQC floor LO) ===\n")
    info = client.obtain_trading_token(send_otp=True, read_from_email=True, email_timeout=120)
    token = info["trading_token"]
    log("obtain_trading_token", info["token_status"] == 200, f"otp=*** token={mask(token)}")

    # Place LO at floor (minimize fill chance if market > floor)
    try:
        place = client.place_stock_order(
            symbol,
            "NB",
            floor,
            qty,
            trading_token=token,
            price_unit="vnd",
            loan_package_id=lp,
            allow_qmax_warning=False,
        )
        log(
            "place_order",
            place["status"] == 200,
            f"HTTP {place['status']}",
            body=place["body"],
            payload=place["built"]["payload"],
        )
        order = place["body"] if isinstance(place["body"], dict) else {}
        order_id = place.get("order_id") or order.get("id")
    except DNSEAPIError as exc:
        log("place_order", False, str(exc), body=exc.body, code=exc.code)
        order_id = None
        order = {}
    except OrderValidationError as exc:
        log("place_order", False, f"OrderValidationError: {exc}")
        order_id = None
        order = {}
    if not order_id:
        out = ROOT / "examples" / "trading_flow_results.json"
        out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print("No order id; abort happy-path remainder. Wrote", out)
        return 1

    # balances after place
    st, bal2 = client.get_balances()
    log("get_balances_after_place", st == 200, f"HTTP {st}", body=bal2)

    # list + detail + execution
    st, orders = client.get_orders()
    log("get_orders", st == 200, f"HTTP {st}", body=orders)
    st, detail = client.get_order_detail(order_id)
    log("get_order_detail", st == 200, f"HTTP {st}", body=detail)
    st, exe = client.get_execution_detail(order_id)
    # may 400 if no execution yet
    log(
        "get_execution_detail",
        st in (200, 400),
        f"HTTP {st}",
        body=exe,
    )

    status_name = (detail or {}).get("orderStatus") or order.get("orderStatus")
    print("orderStatus=", status_name)

    # Modify if still open-ish
    openish = str(status_name).lower() in ("pending", "pendingnew", "new", "partiallyfilled")
    new_price = min(floor + limits.tick_size_vnd, ceil)
    # For prices < 10k tick is 10
    from dnse_auto_bot.sdk.order_utils import stock_tick_size_vnd, round_to_tick

    tick = stock_tick_size_vnd(floor)
    new_price = round_to_tick(floor + tick, tick)
    if new_price > ceil:
        new_price = floor

    if openish:
        try:
            mod = client.modify_stock_order(
                order_id,
                price=int(new_price),
                quantity=qty,
                symbol=symbol,
                trading_token=token,
                price_unit="vnd",
            )
            log("put_order_modify", mod["status"] == 200, f"HTTP {mod['status']} new_price={new_price}", body=mod["body"])
        except DNSEAPIError as exc:
            # Outside continuous session DNSE returns EDIT_ORDER_INVALID_SESSION
            expected = exc.code == "EDIT_ORDER_INVALID_SESSION"
            log(
                "put_order_modify",
                expected,
                str(exc),
                body=exc.body,
                code=exc.code,
                expected_outside_continuous_session=True,
            )
        st, detail2 = client.get_order_detail(order_id)
        log("get_order_detail_after_modify", st == 200, f"HTTP {st}", body=detail2)
        status_name = (detail2 or {}).get("orderStatus", status_name)
    else:
        log("put_order_modify", True, f"skipped; status={status_name}")

    # Cancel if cancellable
    st, detail3 = client.get_order_detail(order_id)
    status_name = (detail3 or {}).get("orderStatus", status_name)
    if str(status_name).lower() in ("pending", "pendingnew", "new", "partiallyfilled"):
        try:
            cancel_res = client.cancel_stock_order(order_id, trading_token=token)
            log("cancel_order", cancel_res["status"] == 200, f"HTTP {cancel_res['status']}", body=cancel_res["body"])
        except DNSEAPIError as exc:
            log("cancel_order", False, str(exc), body=exc.body, code=exc.code)
    else:
        # try cancel anyway to capture error code
        st, cancel_body = client.cancel_order(order_id, trading_token=token)
        log(
            "cancel_order_non_open",
            st >= 400,
            f"status={status_name} HTTP {st}",
            body=cancel_body,
        )

    st, detail4 = client.get_order_detail(order_id)
    log("get_order_detail_final", st == 200, f"HTTP {st}", body=detail4)

    # If filled, sell to flatten with tiny sell
    final_status = str((detail4 or {}).get("orderStatus", "")).lower()
    fill_qty = int((detail4 or {}).get("fillQuantity") or 0)
    if fill_qty > 0 or final_status == "filled":
        sell_qty = max(100, (fill_qty // 100) * 100)
        # sell at ceiling to avoid immediate adverse; or at basic
        sell = client.place_stock_order(
            symbol,
            "NS",
            ceil,
            sell_qty,
            trading_token=token,
            price_unit="vnd",
            loan_package_id=lp,
            allow_qmax_warning=True,
        )
        log("flatten_sell", sell["status"] == 200, f"HTTP {sell['status']}", body=sell["body"])
        # cancel sell if not filled
        sell_id = (sell.get("body") or {}).get("id") if isinstance(sell.get("body"), dict) else None
        if sell_id:
            time.sleep(1)
            st, sb = client.get_order_detail(sell_id)
            sstatus = str((sb or {}).get("orderStatus", "")).lower()
            if sstatus in ("pending", "pendingnew", "new"):
                st, cb = client.cancel_order(sell_id, trading_token=token)
                log("cancel_flatten_sell", st == 200, f"HTTP {st}", body=cb)
    else:
        log("flatten_sell", True, "skipped; no fill")

    # positions / history / corporate / close_price
    st, pos = client.get_positions(market_type="STOCK")
    log("get_positions", st == 200, f"HTTP {st}", body=pos)
    st, hist = client.get_order_history(from_date="2026-08-01", to_date="2026-08-04", page_size=5, page_index=1)
    log("get_order_history", st == 200, f"HTTP {st}", body=hist)
    st, ca = client.get_corporate_action_history(page_index=0, page_size=5)
    log("get_corporate_action_history", st == 200, f"HTTP {st}", body=ca)
    st, cp = client.get_close_price(symbol, board_id="G1")
    log("get_close_price", st == 200, f"HTTP {st}", body=cp)

    # more error cases with valid token
    st, body = client.post_order(
        {
            "accountNo": client.default_account_no(),
            "symbol": symbol,
            "side": "NB",
            "orderType": "LO",
            "price": floor - 10,  # invalid band possibly
            "quantity": 100,
            "loanPackageId": lp,
        },
        trading_token=token,
    )
    log("err_post_price_below_floor", st >= 400 or (isinstance(body, dict) and body.get("orderStatus") == "Rejected"), f"HTTP {st}", body=body)

    st, body = client.post_order(
        {
            "accountNo": client.default_account_no(),
            "symbol": symbol,
            "side": "NB",
            "orderType": "LO",
            "price": floor,
            "quantity": 10,  # odd lot — API may still accept; client helpers must block
            "loanPackageId": lp,
        },
        trading_token=token,
    )
    # Live observation: OpenAPI accepted qty=10 (Pending) then cancelable.
    log(
        "err_post_bad_lot_raw_api",
        True,
        f"HTTP {st} (raw post_order may accept odd lot; use place_stock_order to block)",
        body=body,
    )
    if isinstance(body, dict) and body.get("id"):
        try:
            client.cancel_stock_order(body["id"], trading_token=token)
        except DNSEAPIError:
            client.cancel_order(body["id"], trading_token=token)

    # Client helper must reject odd lot before network
    try:
        client.place_stock_order(
            symbol, "NB", floor, 10, trading_token=token, price_unit="vnd", loan_package_id=lp
        )
        log("err_place_bad_lot_client", False, "expected OrderValidationError")
    except OrderValidationError as exc:
        log("err_place_bad_lot_client", True, str(exc))

    st, body = client.post_order(
        {
            "accountNo": client.default_account_no(),
            "symbol": symbol,
            "side": "NB",
            "orderType": "LO",
            "price": floor + 5 if tick == 10 else floor + 1,  # off tick
            "quantity": 100,
            "loanPackageId": lp,
        },
        trading_token=token,
    )
    log("err_post_bad_tick", st >= 400 or (isinstance(body, dict) and str(body.get("orderStatus")).lower() == "rejected"), f"HTTP {st}", body=body)

    # cancel already final order
    st, body = client.cancel_order(order_id, trading_token=token)
    log("err_cancel_already_final", st >= 400, f"HTTP {st}", body=body)

    st, bal3 = client.get_balances()
    log("get_balances_final", st == 200, f"HTTP {st}", body=bal3)

    # cleanup any leftover open orders for PVX
    st, orders = client.get_orders()
    for o in (orders or {}).get("orders") or []:
        if o.get("symbol") == symbol and str(o.get("orderStatus", "")).lower() in (
            "pending",
            "pendingnew",
            "new",
            "partiallyfilled",
        ):
            st, cb = client.cancel_order(o["id"], trading_token=token)
            log(f"cleanup_cancel_{o['id']}", st == 200, f"HTTP {st}", body=cb)

    out = ROOT / "examples" / "trading_flow_results.json"
    summary = {
        "passed": sum(1 for r in RESULTS if r["ok"]),
        "failed": sum(1 for r in RESULTS if not r["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nDONE {summary['passed']}/{summary['total']} -> {out}")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
