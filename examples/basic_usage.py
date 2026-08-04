#!/usr/bin/env python3
"""Minimal DNSEClientV2 usage examples (REST + WebSocket)."""
from __future__ import annotations

import asyncio
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dnse_auto_bot import DNSEAPIError, DNSEClientV2


def rest_demo() -> None:
    client = DNSEClientV2()
    status, accounts = client.get_accounts()
    print("accounts", status, accounts.get("investorId"), client.default_account_no())

    status, quote = client.get_latest_quote("HPG", board_id="G1")
    print("latest quote", status, quote["quotes"][0]["bid"][:1] if quote.get("quotes") else quote)

    status, ohlc = client.get_ohlc(
        "STOCK",
        query={"symbol": "HPG", "resolution": "1D", "from": 1785550000, "to": 1785800000},
    )
    print("ohlc close", status, ohlc.get("c"))

    # error handling
    strict = DNSEClientV2(raise_on_error=True)
    try:
        strict.get_order_detail(order_id="1")
    except DNSEAPIError as exc:
        print("caught", exc.status, exc.code)


async def ws_demo() -> None:
    client = DNSEClientV2()

    def on_quote(q):
        print("WS quote", q)

    await client.ws_connect()
    await client.subscribe_quotes(["HPG"], on_quote=on_quote, board_id="G1")
    await asyncio.sleep(5)
    await client.ws_disconnect()


if __name__ == "__main__":
    rest_demo()
    asyncio.run(ws_demo())
