#!/usr/bin/env python3
"""Comprehensive re-verification of DNSEClientV2 + dnse_sdk (changelog 2026-08-06)."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dnse_sdk.dnse as dnse_pkg
from dnse_sdk.dnse.api.common import DEFAULT_API_VERSION
from dnse_auto_bot.sdk.client import DNSEClientV2
from dnse_auto_bot.sdk.hardened_ws import HardenedTradingClient


def main() -> int:
    report = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "sdk_origin": Path(dnse_pkg.__file__).resolve().as_posix(),
        "api_version": DEFAULT_API_VERSION,
        "checks": {},
        "summary": {"pass": 0, "fail": 0, "skip": 0},
        "errors": [],
    }

    def ok(name: str, detail=None):
        report["checks"][name] = {"status": "PASS", "detail": detail}
        report["summary"]["pass"] += 1
        print(f"PASS  {name}" + (f"  ({detail})" if detail else ""))

    def fail(name: str, detail=None):
        report["checks"][name] = {"status": "FAIL", "detail": str(detail)}
        report["summary"]["fail"] += 1
        report["errors"].append(f"{name}: {detail}")
        print(f"FAIL  {name}  {detail}")

    def skip(name: str, detail=None):
        report["checks"][name] = {"status": "SKIP", "detail": detail}
        report["summary"]["skip"] += 1
        print(f"SKIP  {name}  {detail}")

    # --- structural ---
    if "dnse_sdk" not in report["sdk_origin"]:
        fail("sdk_origin_dnse_sdk", report["sdk_origin"])
    else:
        ok("sdk_origin_dnse_sdk", report["sdk_origin"])

    if DEFAULT_API_VERSION == "2026-07-23":
        ok("api_version_2026-07-23")
    else:
        fail("api_version_2026-07-23", DEFAULT_API_VERSION)

    if Path(ROOT / "dnse").exists():
        fail("local_dnse_removed", "dnse/ still exists")
    else:
        ok("local_dnse_removed")

    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    now = int(time.time())
    from_ts = now - 86400

    def expect_http(name, fn, *, allow=(200,), dry_ok=False):
        try:
            st, body = fn()
            if dry_ok and st == 0 and body is None:
                ok(name, "DRY_OK")
                return st, body
            if isinstance(st, int) and st in allow:
                snippet = str(body)[:100].replace("\n", " ") if body is not None else None
                ok(name, f"HTTP {st}" + (f" | {snippet}" if snippet else ""))
            else:
                fail(name, f"HTTP {st}: {str(body)[:200]}")
            return st, body
        except Exception as exc:
            fail(name, f"{type(exc).__name__}: {exc}")
            return None, None

    # --- REST classic ---
    expect_http("rest_get_accounts", client.get_accounts)
    expect_http("rest_get_balances", client.get_balances)
    expect_http(
        "rest_get_working_dates",
        client.get_working_dates,
    )
    expect_http(
        "rest_get_lastest_session",
        lambda: client.get_lastest_session(tsc_prod_grp_id="FIO", board_id="G1"),
    )
    expect_http(
        "rest_get_ohlc",
        lambda: client.get_ohlc(
            "derivative",
            query={
                "symbol": "VN30F1M",
                "resolution": "5",
                "from": now - 3 * 86400,
                "to": now,
            },
        ),
    )
    expect_http(
        "rest_get_quotes",
        lambda: client.get_quotes("VN30F1M", from_date=from_ts, to_date=now, limit=5),
    )
    expect_http(
        "rest_get_trades",
        lambda: client.get_trades("VN30F1M", from_date=from_ts, to_date=now, limit=5),
    )
    expect_http(
        "rest_get_foreign_trading",
        lambda: client.get_foreign_trading(
            "VN30F1M", from_date=from_ts, to_date=now, limit=5
        ),
    )
    expect_http(
        "rest_get_positions",
        lambda: client.get_positions(market_type="DERIVATIVE"),
    )

    # --- changelog 2026-08-06 new / updated ---
    expect_http(
        "new_get_expected_price",
        lambda: client.get_expected_price(
            "VN30F1M", from_date=from_ts, to_date=now, limit=5
        ),
    )
    st, orders = expect_http(
        "new_get_orders_paginated",
        lambda: client.get_orders(
            market_type="DERIVATIVE", page_index=0, page_size=20
        ),
    )
    if isinstance(orders, dict):
        if all(k in orders for k in ("pageIndex", "pageSize")) or "orders" in orders:
            ok("new_get_orders_has_pagination_fields", list(orders.keys())[:8])
        else:
            fail("new_get_orders_has_pagination_fields", list(orders.keys()))

    # orderId type awareness (empty book OK)
    if isinstance(orders, dict):
        for o in (orders.get("orders") or [])[:3]:
            oid = o.get("orderId") if isinstance(o, dict) else None
            if oid is not None and not isinstance(oid, str):
                fail("breaking_orderId_is_string", f"got {type(oid).__name__}: {oid}")
                break
        else:
            ok("breaking_orderId_is_string", "no orders or all string/absent")

    expect_http(
        "new_get_pnl_configs_alias_dry",
        lambda: client.get_pnl_configs_position("0", dry_run=True),
        dry_ok=True,
    )
    expect_http(
        "new_get_position_pnl_configs_dry",
        lambda: client.get_position_pnl_configs("0", dry_run=True),
        dry_ok=True,
    )
    expect_http(
        "new_post_order_account_path_dry",
        lambda: client.post_order(
            {
                "accountNo": client.default_account_no() or "000",
                "symbol": "VN30F1M",
                "side": "NB",
                "orderType": "LO",
                "price": 1000,
                "quantity": 1,
                "loanPackageId": 0,
            },
            "dry-token",
            market_type="DERIVATIVE",
            order_category="NORMAL",
            dry_run=True,
        ),
        dry_ok=True,
    )

    # balances may include bond/egg fields (informational)
    st, bal = client.get_balances()
    if st == 200 and isinstance(bal, dict):
        keys = list(bal.keys())
        ok("balances_keys", keys)
        if "bond" in bal or "egg" in bal or "stock" in bal:
            ok("balances_has_asset_sections", [k for k in ("stock", "derivative", "bond", "egg") if k in bal])
    else:
        fail("balances_keys", f"{st}")

    # typed resource facade (opt-in)
    try:
        from dnse_auto_bot.sdk.models import AccountBalanceResponse, AccountsResponse

        st, acc_m = client.accounts.list(typed=True)
        if st == 200 and isinstance(acc_m, AccountsResponse):
            ok("typed_accounts_list", f"n={len(acc_m.accounts)}")
        else:
            fail("typed_accounts_list", f"{st} {type(acc_m).__name__}")
        st, bal_m = client.accounts.balances(typed=True)
        if st == 200 and isinstance(bal_m, AccountBalanceResponse):
            ok("typed_accounts_balances", True)
        else:
            fail("typed_accounts_balances", f"{st} {type(bal_m).__name__}")
    except Exception as exc:
        fail("typed_accounts_list", f"{type(exc).__name__}: {exc}")

    # --- WS hardened ---
    async def ws_run():
        try:
            ws = await client.ws_connect(max_retries=0)
            if not isinstance(ws, HardenedTradingClient):
                fail("ws_hardened_type", type(ws).__name__)
            else:
                ok("ws_hardened_type", "HardenedTradingClient")
            if not ws.is_connected:
                fail("ws_is_connected", False)
            else:
                ok("ws_is_connected")
            if not ws.is_healthy:
                fail("ws_is_healthy_initial", False)
            else:
                ok("ws_is_healthy_initial")

            await client.subscribe_ohlc(["VN30F1M"], resolution="5")
            ok("ws_subscribe_ohlc")
            await client.subscribe_expected_price(["VN30F1M"])
            ok("ws_subscribe_expected_price")
            await client.subscribe_quotes(["VN30F1M"])
            ok("ws_subscribe_quotes")

            typed_got = {"n": 0, "ok": False}

            def on_quote_typed(payload):
                typed_got["n"] += 1
                from dnse_auto_bot.sdk.models.stream import StreamQuote

                typed_got["ok"] = isinstance(payload, StreamQuote) or hasattr(
                    payload, "symbol"
                )

            await client.subscribe_quotes(
                ["VN30F1M"], on_quote=on_quote_typed, typed=True
            )
            ok("ws_subscribe_quotes_typed")

            await asyncio.sleep(3.0)
            if typed_got["n"] > 0:
                ok("ws_typed_quote_callback", f"n={typed_got['n']} model={typed_got['ok']}")
            else:
                skip("ws_typed_quote_callback", "no quote in window (off-hours ok)")

            if ws.is_healthy:
                ok("ws_healthy_after_wait", f"last_msg={getattr(ws, '_last_message_at', None)}")
            else:
                fail("ws_healthy_after_wait", "unhealthy")

            # attrs used by bot
            for attr in ("client_pong_interval", "max_session_seconds", "max_retries"):
                if hasattr(ws, attr):
                    ok(f"ws_attr_{attr}", getattr(ws, attr))
                else:
                    fail(f"ws_attr_{attr}", "missing")

            await client.ws_disconnect()
            ok("ws_disconnect")
        except Exception as exc:
            fail("ws_suite", f"{exc}\n{traceback.format_exc()}")

    asyncio.run(ws_run())

    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    out = ROOT / "dnse_auto_bot" / "runtime" / "dnse_reverify_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(report["summary"], indent=2))
    print("WROTE", out)
    if report["errors"]:
        print("ERRORS:")
        for e in report["errors"]:
            print(" -", e)
    return 0 if report["summary"]["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
