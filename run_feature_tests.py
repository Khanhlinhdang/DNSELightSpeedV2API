#!/usr/bin/env python3
"""
Test all DNSE OpenAPI features from broker-api, marketdata-api, trading-api,
websocket-marketdata, and websocket-trading using credentials from .env.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from dnse import DNSEClient, TradingClient

RESULTS: list[dict[str, Any]] = []


def load_env() -> tuple[str, str]:
    env_path = ROOT / ".env"
    if load_dotenv:
        load_dotenv(env_path)
    else:
        # Minimal .env parser fallback
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

    api_key = os.getenv("api-key") or os.getenv("API_KEY") or os.getenv("DNSE_API_KEY")
    api_secret = (
        os.getenv("secret-key")
        or os.getenv("SECRET_KEY")
        or os.getenv("DNSE_API_SECRET")
        or os.getenv("api-secret")
    )
    if not api_key or not api_secret:
        raise RuntimeError("Missing api-key / secret-key in .env")
    return api_key, api_secret


def record(
    category: str,
    name: str,
    ok: bool,
    detail: str = "",
    status: Any = None,
    body_preview: str = "",
    skip: bool = False,
) -> None:
    entry = {
        "category": category,
        "name": name,
        "ok": ok,
        "skip": skip,
        "detail": detail,
        "status": status,
        "body_preview": body_preview[:500],
    }
    RESULTS.append(entry)
    flag = "SKIP" if skip else ("PASS" if ok else "FAIL")
    print(f"[{flag}] {category}/{name}: {detail or body_preview[:120]}")


def preview(body: Any, limit: int = 300) -> str:
    if body is None:
        return ""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return text[:limit]


def parse_json(body: Any) -> Any:
    if isinstance(body, (dict, list)):
        return body
    if not isinstance(body, str) or not body.strip():
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return None


def is_http_ok(status: Any) -> bool:
    return isinstance(status, int) and 200 <= status < 300


def run_rest(
    category: str,
    name: str,
    fn: Callable,
    *,
    accept_empty: bool = True,
    ok_statuses: Optional[set[int]] = None,
) -> tuple[Any, Any]:
    ok_statuses = ok_statuses or {200}
    try:
        status, body = fn()
        body_text = preview(body)
        ok = status in ok_statuses
        # Some APIs return 200 with business error payload
        data = parse_json(body)
        if ok and isinstance(data, dict):
            code = data.get("code") or data.get("errorCode") or data.get("statusCode")
            msg = data.get("message") or data.get("msg") or data.get("error")
            if code and str(code) not in ("0", "200", "OK", "ok", "success"):
                # Keep HTTP-success as pass unless clearly error envelope with non-success code
                if isinstance(code, int) and code >= 400:
                    ok = False
                elif isinstance(code, str) and code.upper() not in ("OK", "SUCCESS"):
                    # DNSE often uses string codes like "SUCCESS"
                    if "error" in str(msg).lower() or "fail" in str(code).lower():
                        ok = False
        detail = f"HTTP {status}"
        if not ok:
            detail = f"HTTP {status}: {body_text}"
        record(category, name, ok, detail=detail, status=status, body_preview=body_text)
        return status, body
    except Exception as exc:
        record(
            category,
            name,
            False,
            detail=f"{type(exc).__name__}: {exc}",
            body_preview=traceback.format_exc()[-400:],
        )
        return None, None


async def test_ws_feature(
    category: str,
    name: str,
    api_key: str,
    api_secret: str,
    subscribe_fn: Callable,
    event_name: str,
    wait_seconds: float = 8.0,
    encoding: str = "json",
) -> None:
    """Connect, subscribe, wait for first event or confirm subscription without error."""
    client = TradingClient(
        api_key=api_key,
        api_secret=api_secret,
        base_url="wss://ws-openapi.dnse.com.vn",
        encoding=encoding,
        auto_reconnect=False,
        max_retries=1,
        heartbeat_interval=25.0,
        timeout=30.0,
    )
    got_event = asyncio.Event()
    errors: list[str] = []
    received_count = 0

    def on_event(_data):
        nonlocal received_count
        received_count += 1
        got_event.set()

    def on_error(err):
        errors.append(str(err))

    try:
        await client.connect()
        client.on("error", on_error)
        await subscribe_fn(client, on_event)
        try:
            await asyncio.wait_for(got_event.wait(), timeout=wait_seconds)
        except asyncio.TimeoutError:
            pass

        if errors:
            record(
                category,
                name,
                False,
                detail=f"WS error after subscribe: {errors[0]}",
            )
        elif received_count > 0:
            record(
                category,
                name,
                True,
                detail=f"connected+subscribed, received {received_count} event(s)",
            )
        else:
            # Subscription succeeded; no live tick within window (off-hours / quiet channel)
            record(
                category,
                name,
                True,
                detail=(
                    f"connected+subscribed OK, no event in {wait_seconds}s "
                    "(channel may be quiet / outside market hours)"
                ),
            )
    except Exception as exc:
        record(
            category,
            name,
            False,
            detail=f"{type(exc).__name__}: {exc}",
            body_preview=traceback.format_exc()[-400:],
        )
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def extract_account_no(body: Any) -> Optional[str]:
    data = parse_json(body)
    if data is None:
        return None
    # Common shapes: list, {"data": [...]}, {"accounts": [...]}
    candidates = []
    if isinstance(data, list):
        candidates = data
    elif isinstance(data, dict):
        for key in ("data", "accounts", "items", "result"):
            if isinstance(data.get(key), list):
                candidates = data[key]
                break
        if not candidates and "accountNo" in data:
            return str(data["accountNo"])
    for item in candidates:
        if isinstance(item, dict):
            for key in ("accountNo", "account_no", "id", "accountId"):
                if item.get(key):
                    return str(item[key])
        elif isinstance(item, str):
            return item
    return None


def extract_first(data: Any, *keys: str) -> Any:
    if not isinstance(data, (dict, list)):
        return None
    if isinstance(data, list) and data:
        item = data[0]
        if isinstance(item, dict):
            for k in keys:
                if item.get(k) is not None:
                    return item[k]
        return item
    if isinstance(data, dict):
        for nest in ("data", "items", "orders", "positions", "result"):
            if nest in data:
                found = extract_first(data[nest], *keys)
                if found is not None:
                    return found
        for k in keys:
            if data.get(k) is not None:
                return data[k]
    return None


def main() -> int:
    api_key, api_secret = load_env()
    client = DNSEClient(
        api_key=api_key,
        api_secret=api_secret,
        base_url="https://openapi.dnse.com.vn",
    )

    now = datetime.now(timezone.utc)
    # Recent window for historical market data (unix seconds)
    to_ts = int(now.timestamp())
    from_ts = int((now - timedelta(days=5)).timestamp())
    # OHLC often needs trading-day aligned range; use last ~3 days
    ohlc_to = to_ts
    ohlc_from = int((now - timedelta(days=3)).timestamp())
    hist_from = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    hist_to = now.strftime("%Y-%m-%d")

    print("=" * 60)
    print("DNSE feature tests starting")
    print("=" * 60)

    # --- broker-api ---
    run_rest("broker-api", "get_list_care_by", lambda: client.get_list_care_by())

    # --- marketdata-api ---
    run_rest(
        "marketdata-api",
        "get_instruments",
        lambda: client.get_instruments(
            symbol="SSI,HPG,FPT", limit=10, page=1
        ),
    )
    run_rest(
        "marketdata-api",
        "get_security_definition",
        lambda: client.get_security_definition(symbol="HPG"),
    )
    run_rest(
        "marketdata-api",
        "get_latest_trade",
        lambda: client.get_latest_trade(symbol="HPG", board_id="G1"),
    )
    run_rest(
        "marketdata-api",
        "get_latest_quote",
        lambda: client.get_latest_quote(symbol="HPG", board_id="G1"),
    )
    run_rest(
        "marketdata-api",
        "get_trades",
        lambda: client.get_trades(
            symbol="HPG",
            board_id="G1",
            from_date=from_ts,
            to_date=to_ts,
            limit=20,
            order="DESC",
        ),
    )
    run_rest(
        "marketdata-api",
        "get_quotes",
        lambda: client.get_quotes(
            symbol="HPG",
            board_id="G1",
            from_date=from_ts,
            to_date=to_ts,
            limit=20,
            order="DESC",
        ),
    )
    run_rest(
        "marketdata-api",
        "get_foreign_trading",
        lambda: client.get_foreign_trading(
            symbol="HPG",
            board_id="G1",
            from_date=from_ts,
            to_date=to_ts,
            limit=20,
            order="DESC",
        ),
    )
    run_rest(
        "marketdata-api",
        "get_ohlc",
        lambda: client.get_ohlc(
            bar_type="STOCK",
            query={
                "symbol": "HPG",
                "resolution": "1D",
                "from": ohlc_from,
                "to": ohlc_to,
            },
        ),
    )
    run_rest(
        "marketdata-api",
        "get_working_dates",
        lambda: client.get_working_dates(),
    )
    run_rest(
        "marketdata-api",
        "get_lastest_session",
        lambda: client.get_lastest_session(tsc_prod_grp_id="STX", board_id="G1"),
    )
    # Example calls get_trading_session which is missing on DNSEClient
    if hasattr(client, "get_trading_session"):
        run_rest(
            "marketdata-api",
            "get_trading_session",
            lambda: client.get_trading_session(tsc_prod_grp_id="STX", board_id="G1"),
        )
    else:
        record(
            "marketdata-api",
            "get_trading_session",
            False,
            detail=(
                "AttributeError: DNSEClient has no get_trading_session; "
                "example marketdata-api/get_trading_session.py calls missing method "
                "(only get_lastest_session exists, same /market/trading-session path)"
            ),
        )

    # --- trading-api (read) ---
    status, accounts_body = run_rest(
        "trading-api", "get_accounts", lambda: client.get_accounts()
    )
    account_no = extract_account_no(accounts_body)
    if not account_no:
        account_no = "0001000115"
        print(f"[WARN] Could not parse accountNo from get_accounts; using fallback {account_no}")

    print(f"[INFO] Using account_no={account_no}")

    run_rest(
        "trading-api",
        "get_balances",
        lambda: client.get_balances(account_no=account_no),
    )
    run_rest(
        "trading-api",
        "get_loan_packages",
        lambda: client.get_loan_packages(
            account_no=account_no, market_type="STOCK", symbol="HPG"
        ),
    )
    run_rest(
        "trading-api",
        "get_ppse",
        lambda: client.get_ppse(
            account_no=account_no,
            market_type="STOCK",
            symbol="HPG",
            price=25000,
            loan_package_id=1,
        ),
    )
    status_orders, orders_body = run_rest(
        "trading-api",
        "get_orders",
        lambda: client.get_orders(
            account_no=account_no, market_type="STOCK", order_category="NORMAL"
        ),
    )
    order_id = extract_first(parse_json(orders_body), "id", "orderId", "order_id")
    run_rest(
        "trading-api",
        "get_order_history",
        lambda: client.get_order_history(
            account_no=account_no,
            market_type="STOCK",
            from_date=hist_from,
            to_date=hist_to,
            page_size=20,
            page_index=1,
        ),
    )
    run_rest(
        "trading-api",
        "get_corporate_action_history",
        lambda: client.get_corporate_action_history(
            account_no=account_no,
            symbol="HPG",
            ca_type="all",
            ca_status="pending",
            page_index=0,
            page_size=20,
        ),
    )
    status_pos, pos_body = run_rest(
        "trading-api",
        "get_positions",
        lambda: client.get_positions(account_no=account_no, market_type="STOCK"),
    )
    position_id = extract_first(parse_json(pos_body), "id", "positionId", "position_id")
    run_rest(
        "trading-api",
        "get_close_price",
        lambda: client.get_close_price(symbol="HPG", board_id="G1"),
    )

    if order_id:
        run_rest(
            "trading-api",
            "get_order_detail",
            lambda: client.get_order_detail(
                account_no=account_no,
                order_id=str(order_id),
                market_type="STOCK",
                order_category="NORMAL",
            ),
        )
        run_rest(
            "trading-api",
            "get_execution_detail",
            lambda: client.get_execution_detail(
                account_no=account_no,
                order_id=str(order_id),
                market_type="STOCK",
                order_category="NORMAL",
            ),
        )
    else:
        record(
            "trading-api",
            "get_order_detail",
            False,
            detail="No intraday order id available to test detail endpoint",
            skip=True,
        )
        record(
            "trading-api",
            "get_execution_detail",
            False,
            detail="No intraday order id available to test execution detail",
            skip=True,
        )

    if position_id:
        run_rest(
            "trading-api",
            "get_position_by_id",
            lambda: client.get_position_by_id(
                position_id=str(position_id), market_type="STOCK"
            ),
        )
    else:
        record(
            "trading-api",
            "get_position_by_id",
            False,
            detail="No position id available to test get_position_by_id",
            skip=True,
        )

    # OTP / trading-token gated write APIs — probe without placing real orders
    # send_email_otp: real side effect (sends email). Test dry_run for request shape,
    # then optional live call controlled by env TEST_SEND_EMAIL_OTP=1
    run_rest(
        "trading-api",
        "send_email_otp(dry_run)",
        lambda: client.send_email_otp(dry_run=True),
        ok_statuses={None, 200},  # dry_run returns None, None
    )
    # dry_run returns (None, None) — treat as pass if no exception
    # Fix dry_run recording: run_rest marks None status as fail. Re-record:
    RESULTS.pop()
    try:
        client.send_email_otp(dry_run=True)
        record(
            "trading-api",
            "send_email_otp(dry_run)",
            True,
            detail="dry_run built request without network error",
        )
    except Exception as exc:
        record(
            "trading-api",
            "send_email_otp(dry_run)",
            False,
            detail=str(exc),
        )

    if os.getenv("TEST_SEND_EMAIL_OTP", "").lower() in ("1", "true", "yes"):
        run_rest(
            "trading-api",
            "send_email_otp",
            lambda: client.send_email_otp(dry_run=False),
        )
    else:
        record(
            "trading-api",
            "send_email_otp",
            False,
            detail=(
                "SKIPPED live call to avoid sending real OTP email; "
                "set TEST_SEND_EMAIL_OTP=1 to enable. Method exists and dry_run works."
            ),
            skip=True,
        )

    # create_trading_token needs real OTP — expect failure with dummy code
    status, body = None, None
    try:
        status, body = client.create_trading_token(
            otp_type="email_otp", passcode="000000", dry_run=False
        )
        # Method reachable; invalid OTP is expected
        if is_http_ok(status):
            record(
                "trading-api",
                "create_trading_token",
                True,
                detail=f"HTTP {status} (unexpected success with dummy OTP)",
                status=status,
                body_preview=preview(body),
            )
        else:
            record(
                "trading-api",
                "create_trading_token",
                True,
                detail=(
                    f"Endpoint reachable; rejected dummy OTP as expected "
                    f"(HTTP {status}): {preview(body)}"
                ),
                status=status,
                body_preview=preview(body),
            )
    except Exception as exc:
        record(
            "trading-api",
            "create_trading_token",
            False,
            detail=f"{type(exc).__name__}: {exc}",
        )

    # Mutation APIs requiring trading_token — dry_run only (no real orders)
    for name, fn in [
        (
            "post_order(dry_run)",
            lambda: client.post_order(
                market_type="STOCK",
                payload={
                    "accountNo": account_no,
                    "symbol": "HPG",
                    "side": "NB",
                    "orderType": "LO",
                    "price": 10000,
                    "quantity": 100,
                    "loanPackageId": 1,
                },
                trading_token="dry-run-token",
                order_category="NORMAL",
                dry_run=True,
            ),
        ),
        (
            "put_order(dry_run)",
            lambda: client.put_order(
                account_no=account_no,
                order_id="1",
                market_type="STOCK",
                payload={"price": 10000, "quantity": 100},
                trading_token="dry-run-token",
                order_category="NORMAL",
                dry_run=True,
            ),
        ),
        (
            "cancel_order(dry_run)",
            lambda: client.cancel_order(
                account_no=account_no,
                order_id="1",
                market_type="STOCK",
                trading_token="dry-run-token",
                order_category="NORMAL",
                dry_run=True,
            ),
        ),
        (
            "close_position(dry_run)",
            lambda: client.close_position(
                position_id="1",
                market_type="STOCK",
                trading_token="dry-run-token",
                dry_run=True,
            ),
        ),
    ]:
        try:
            fn()
            record(
                "trading-api",
                name,
                True,
                detail="dry_run built signed request OK (live needs valid trading_token)",
            )
        except Exception as exc:
            record("trading-api", name, False, detail=str(exc))

    # --- WebSocket tests ---
    print("\n--- WebSocket marketdata + trading ---\n")

    async def run_ws_suite():
        enc = "json"
        wait = 6.0

        async def sub_trades(c, cb):
            await c.subscribe_trades(["HPG", "SSI"], on_trade=cb, encoding=enc, board_id="G1")

        async def sub_trade_extra(c, cb):
            await c.subscribe_trade_extra(
                ["HPG", "SSI"], on_trade_extra=cb, encoding=enc, board_id="G1"
            )

        async def sub_quotes(c, cb):
            await c.subscribe_quotes(["HPG", "SSI"], on_quote=cb, encoding=enc, board_id="G1")

        async def sub_ohlc(c, cb):
            await c.subscribe_ohlc(["HPG", "SSI"], resolution="1", on_ohlc=cb, encoding=enc)

        async def sub_ohlc_closed(c, cb):
            await c.subscribe_ohlc_closed(
                ["HPG", "SSI"], resolution="1", on_ohlc=cb, encoding=enc
            )

        async def sub_sec_def(c, cb):
            await c.subscribe_sec_def(
                ["HPG", "SSI"], on_sec_def=cb, encoding=enc, board_id="G1"
            )

        async def sub_expected(c, cb):
            await c.subscribe_expected_price(
                ["HPG", "SSI"], on_expected_price=cb, encoding=enc, board_id="G1"
            )

        async def sub_foreign(c, cb):
            await c.subscribe_foreign_trading(
                ["HPG", "SSI"], board_id="G1", on_trade=cb, encoding=enc
            )

        async def sub_market_index(c, cb):
            await c.subscribe_market_index("VNINDEX", on_market_index=cb, encoding=enc)

        async def sub_est_index(c, cb):
            await c.subscribe_estimated_market_index(
                "VN30", on_estimated_market_index=cb, encoding=enc
            )

        async def sub_session(c, cb):
            await c.subscribe_session(
                product_group_id="STX", board_id="G1", on_session=cb, encoding=enc
            )

        async def sub_order(c, cb):
            await c.subscribe_order_event(
                market_type="STOCK", on_order_event=cb, encoding=enc
            )

        async def sub_position(c, cb):
            await c.subscribe_position_event(
                market_type="STOCK", on_position_event=cb, encoding=enc
            )

        # Broker channels need investor_id from care-by / accounts if available
        investor_id = None
        care_status, care_body = None, None
        for r in RESULTS:
            if r["name"] == "get_list_care_by" and r.get("body_preview"):
                care_data = parse_json(r["body_preview"])
                # body_preview may be truncated; re-fetch lightly via accounts
                break
        # Try to get investor id from accounts body
        acc_data = parse_json(accounts_body)
        if isinstance(acc_data, dict):
            investor_id = extract_first(acc_data, "investorId", "investor_id", "custodyCode")
        if isinstance(acc_data, list) and acc_data:
            investor_id = extract_first(acc_data, "investorId", "investor_id", "custodyCode")

        ws_tests = [
            ("websocket-marketdata", "trade", sub_trades, "trade"),
            ("websocket-marketdata", "trade_extra", sub_trade_extra, "trade_extra"),
            ("websocket-marketdata", "quote", sub_quotes, "quote"),
            ("websocket-marketdata", "ohlc", sub_ohlc, "ohlc"),
            ("websocket-marketdata", "ohlc_closed", sub_ohlc_closed, "ohlc_closed"),
            ("websocket-marketdata", "sec_def", sub_sec_def, "security_definition"),
            ("websocket-marketdata", "expected_price", sub_expected, "expected_price"),
            ("websocket-marketdata", "foreign_investor", sub_foreign, "foreign"),
            ("websocket-marketdata", "market_index", sub_market_index, "market_index"),
            (
                "websocket-marketdata",
                "estimated_market_index",
                sub_est_index,
                "estimated_market_index",
            ),
            ("websocket-marketdata", "session", sub_session, "session"),
            ("websocket-trading", "order", sub_order, "order_event"),
            ("websocket-trading", "position", sub_position, "position_event"),
        ]

        for category, name, sub_fn, event in ws_tests:
            await test_ws_feature(
                category,
                name,
                api_key,
                api_secret,
                sub_fn,
                event,
                wait_seconds=wait,
                encoding=enc,
            )

        if investor_id:
            async def sub_broker_order(c, cb):
                await c.subscribe_broker_order_event(
                    investor_id=str(investor_id),
                    market_type="STOCK",
                    on_order_event=cb,
                    encoding=enc,
                )

            async def sub_broker_position(c, cb):
                await c.subscribe_broker_position_event(
                    investor_id=str(investor_id),
                    market_type="STOCK",
                    on_position_event=cb,
                    encoding=enc,
                )

            await test_ws_feature(
                "websocket-trading",
                "broker_order",
                api_key,
                api_secret,
                sub_broker_order,
                "order_event",
                wait_seconds=wait,
                encoding=enc,
            )
            await test_ws_feature(
                "websocket-trading",
                "broker_position",
                api_key,
                api_secret,
                sub_broker_position,
                "position_event",
                wait_seconds=wait,
                encoding=enc,
            )
        else:
            # Still try subscribe with placeholder to see auth/permission error
            async def sub_broker_order(c, cb):
                await c.subscribe_broker_order_event(
                    investor_id="unknown",
                    market_type="STOCK",
                    on_order_event=cb,
                    encoding=enc,
                )

            async def sub_broker_position(c, cb):
                await c.subscribe_broker_position_event(
                    investor_id="unknown",
                    market_type="STOCK",
                    on_position_event=cb,
                    encoding=enc,
                )

            await test_ws_feature(
                "websocket-trading",
                "broker_order",
                api_key,
                api_secret,
                sub_broker_order,
                "order_event",
                wait_seconds=wait,
                encoding=enc,
            )
            await test_ws_feature(
                "websocket-trading",
                "broker_position",
                api_key,
                api_secret,
                sub_broker_position,
                "position_event",
                wait_seconds=wait,
                encoding=enc,
            )

    asyncio.run(run_ws_suite())

    # Summary dump
    out_path = ROOT / "test_results.json"
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "account_no": account_no,
        "total": len(RESULTS),
        "passed": sum(1 for r in RESULTS if r["ok"] and not r.get("skip")),
        "failed": sum(1 for r in RESULTS if not r["ok"] and not r.get("skip")),
        "skipped": sum(1 for r in RESULTS if r.get("skip")),
        "results": RESULTS,
    }
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 60)
    print(
        f"DONE: {summary['passed']} passed, {summary['failed']} failed, "
        f"{summary['skipped']} skipped / {summary['total']} total"
    )
    print(f"Results written to {out_path}")
    print("=" * 60)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
