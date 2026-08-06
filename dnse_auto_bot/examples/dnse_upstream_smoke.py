#!/usr/bin/env python3
"""Smoke DNSEClientV2 against official dnse_sdk + changelog 2026-08-06. No order place."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.sdk.client import DNSEClientV2
from dnse_auto_bot.sdk.hardened_ws import HardenedTradingClient
from dnse_sdk.dnse.api.common import DEFAULT_API_VERSION
import dnse_sdk.dnse as dnse_pkg


def main() -> int:
    report: dict = {
        "sdk_origin": Path(dnse_pkg.__file__).resolve().as_posix(),
        "api_version": DEFAULT_API_VERSION,
        "rest": {},
        "ws": {},
        "errors": [],
    }

    def rec(section: str, name: str, status: str, detail=None) -> None:
        report[section][name] = {"status": status, "detail": detail}

    if "dnse_sdk" not in report["sdk_origin"]:
        report["errors"].append(f"dnse not loaded from dnse_sdk: {report['sdk_origin']}")

    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    now = int(time.time())

    checks = [
        ("get_accounts", lambda: client.get_accounts()),
        ("get_balances", lambda: client.get_balances()),
        ("get_working_dates", lambda: client.get_working_dates()),
        (
            "get_lastest_session",
            lambda: client.get_lastest_session(tsc_prod_grp_id="FIO", board_id="G1"),
        ),
        ("get_ohlc", lambda: client.get_ohlc(
            "derivative",
            query={"symbol": "VN30F1M", "resolution": "5", "from": now - 3 * 86400, "to": now},
        )),
        ("get_quotes", lambda: client.get_quotes("VN30F1M", from_date=now - 86400, to_date=now, limit=5)),
        ("get_trades", lambda: client.get_trades("VN30F1M", from_date=now - 86400, to_date=now, limit=5)),
        ("get_foreign_trading", lambda: client.get_foreign_trading(
            "VN30F1M", from_date=now - 86400, to_date=now, limit=5
        )),
        ("get_expected_price", lambda: client.get_expected_price(
            "VN30F1M", from_date=now - 86400, to_date=now, limit=5
        )),
        ("get_orders_paginated", lambda: client.get_orders(
            market_type="DERIVATIVE", page_index=0, page_size=20
        )),
        ("get_positions", lambda: client.get_positions(market_type="DERIVATIVE")),
        ("get_pnl_configs_dry", lambda: client.get_pnl_configs_position("0", dry_run=True)),
        ("get_position_pnl_configs_dry", lambda: client.get_position_pnl_configs("0", dry_run=True)),
        ("post_order_dry", lambda: client.post_order(
            {"accountNo": client.default_account_no() or "000", "symbol": "VN30F1M", "side": "NB",
             "orderType": "LO", "price": 1000, "quantity": 1, "loanPackageId": 0},
            "dry-token",
            market_type="DERIVATIVE",
            dry_run=True,
        )),
    ]

    for name, fn in checks:
        try:
            st, body = fn()
            if st == 0 and body is None:
                rec("rest", name, "DRY_OK")
            elif isinstance(st, int) and st < 400:
                rec("rest", name, f"OK:{st}", str(body)[:120].replace("\n", " "))
            else:
                rec("rest", name, f"HTTP:{st}", str(body)[:160].replace("\n", " "))
        except Exception as exc:
            rec("rest", name, "ERR", str(exc))
            report["errors"].append(f"{name}: {exc}")

    async def ws_smoke() -> None:
        try:
            ws = await client.ws_connect(max_retries=0)
            assert isinstance(ws, HardenedTradingClient)
            rec("ws", "connect", "OK", f"connected={ws.is_connected} healthy={ws.is_healthy}")
            await client.subscribe_ohlc(["VN30F1M"], resolution="5")
            rec("ws", "subscribe_ohlc", "OK")
            await client.subscribe_expected_price(["VN30F1M"])
            rec("ws", "subscribe_expected_price", "OK")
            await asyncio.sleep(2.0)
            rec("ws", "after_wait", "OK", f"healthy={ws.is_healthy}")
            await client.ws_disconnect()
            rec("ws", "disconnect", "OK")
        except Exception as exc:
            rec("ws", "connect", "ERR", str(exc))
            report["errors"].append(f"ws: {exc}")

    asyncio.run(ws_smoke())

    out = ROOT / "dnse_auto_bot" / "runtime" / "dnse_sdk_smoke_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print("WROTE", out)
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
