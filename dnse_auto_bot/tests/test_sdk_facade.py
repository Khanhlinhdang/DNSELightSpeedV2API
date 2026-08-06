#!/usr/bin/env python3
"""Unit tests for SDK models, resources facade, errors, trading token."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_auto_bot.sdk.client import DNSEClientV2, _maybe_typed_ws_cb, _parse_body
from dnse_auto_bot.sdk.enums import BoardId, MarketType
from dnse_auto_bot.sdk.errors import (
    DNSEAPIError,
    DNSERateLimitError,
    DNSESessionExpiredError,
    RateLimitInfo,
    parse_rate_limit_info,
)
from dnse_auto_bot.sdk.models import (
    AccountBalanceResponse,
    AccountsResponse,
    GetOrdersResponse,
    OrderItem,
    PlaceOrderRequest,
    PositionsResponse,
)
from dnse_auto_bot.sdk.models.stream import StreamOhlc, StreamOrder, parse_stream_payload
from dnse_auto_bot.sdk.sanitize import sanitize_metadata_json


class TestSanitize(unittest.TestCase):
    def test_unescaped_metadata_parses(self):
        # Broken server JSON: metadata value is an unescaped object
        broken = '{"id":"1","metadata": "{"a":1}","symbol":"HPG"}'
        fixed = sanitize_metadata_json(broken)
        data = __import__("json").loads(fixed)
        self.assertEqual(data["id"], "1")
        self.assertEqual(data["symbol"], "HPG")
        # metadata becomes a JSON string of the object
        self.assertIn("a", data["metadata"])

    def test_parse_body_uses_sanitize(self):
        broken = '{"id":"9","metadata": "{"x":2}"}'
        parsed = _parse_body(broken)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["id"], "9")



class TestModels(unittest.TestCase):
    def test_accounts_camel_case(self):
        m = AccountsResponse.model_validate(
            {
                "name": "A",
                "custodyCode": "064X",
                "investorId": "1",
                "accounts": [{"id": "0001", "dealAccount": True}],
            }
        )
        self.assertEqual(m.custody_code, "064X")
        self.assertEqual(m.accounts[0].id, "0001")

    def test_balances_bond_egg(self):
        m = AccountBalanceResponse.model_validate(
            {
                "stock": {"totalCash": 1},
                "derivative": {"remainSecure": 100},
                "bond": {"totalValue": 2},
                "egg": {"totalValue": 3},
            }
        )
        self.assertEqual(m.bond.total_value, 2)
        self.assertEqual(m.egg.total_value, 3)
        self.assertEqual(m.derivative.remain_secure, 100)

    def test_orders_pagination_and_string_id(self):
        m = GetOrdersResponse.model_validate(
            {
                "orders": [{"id": "99", "symbol": "HPG"}],
                "pageIndex": 0,
                "pageSize": 20,
                "totalRecords": 1,
                "totalPages": 1,
            }
        )
        self.assertEqual(m.page_index, 0)
        self.assertEqual(m.orders[0].id, "99")

    def test_positions_field_not_deals(self):
        m = PositionsResponse.model_validate(
            {"positions": [{"id": "1", "symbol": "VN30F1M"}], "total": 1}
        )
        self.assertEqual(len(m.positions), 1)

    def test_place_order_request_dump_alias(self):
        req = PlaceOrderRequest(
            account_no="0001",
            symbol="HPG",
            side="NB",
            order_type="LO",
            quantity=100,
            price=25000,
        )
        d = req.model_dump(by_alias=True)
        self.assertEqual(d["accountNo"], "0001")
        self.assertEqual(d["orderType"], "LO")

    def test_stream_parse(self):
        obj = parse_stream_payload(
            {"T": "b", "symbol": "VN30F1M", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
            event="ohlc",
        )
        self.assertIsInstance(obj, StreamOhlc)
        self.assertEqual(obj.symbol, "VN30F1M")


class TestErrors(unittest.TestCase):
    def test_rate_limit_parse(self):
        info = parse_rate_limit_info(
            {"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "2", "X-RateLimit-Reset": "9999999999"}
        )
        self.assertIsInstance(info, RateLimitInfo)
        self.assertEqual(info.limit, 100)
        self.assertGreater(info.seconds_until_reset, 0)

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(DNSERateLimitError, DNSEAPIError))
        self.assertTrue(issubclass(DNSESessionExpiredError, DNSEAPIError))


class TestClientFacade(unittest.TestCase):
    def _client(self) -> DNSEClientV2:
        c = DNSEClientV2(api_key="k", api_secret="s", raise_on_error=False)
        c._rest = MagicMock()
        return c

    def test_resources_exist(self):
        c = self._client()
        self.assertIsNotNone(c.accounts)
        self.assertIsNotNone(c.orders)
        self.assertIsNotNone(c.positions)
        self.assertIsNotNone(c.market)
        self.assertIsNotNone(c.registration)

    def test_trading_token_injection(self):
        c = self._client()
        c.set_trading_token("tok-1")
        c._rest.post_order.return_value = (None, None)
        st, body = c.post_order(
            {"accountNo": "000C", "symbol": "X"},
            market_type="DERIVATIVE",
            dry_run=True,
        )
        # dry_run on mock still called with resolved token
        self.assertEqual(c.trading_token, "tok-1")
        # When dry_run=True official returns None,None — our wrap returns 0,None
        # but mock returns that after being called
        args = c._rest.post_order.call_args
        self.assertEqual(args[0][3], "tok-1")

    def test_accounts_resource_delegates(self):
        c = self._client()
        c._rest.get_accounts.return_value = (None, None)
        st, _ = c.accounts.list(dry_run=True)
        c._rest.get_accounts.assert_called()

    def test_typed_accounts_balances_orders(self):
        c = self._client()
        c.get_accounts = MagicMock(
            return_value=(
                200,
                {
                    "name": "A",
                    "custodyCode": "064X",
                    "investorId": "1",
                    "accounts": [{"id": "0001"}],
                },
            )
        )
        st, body = c.accounts.list(typed=True)
        self.assertEqual(st, 200)
        self.assertIsInstance(body, AccountsResponse)
        self.assertEqual(body.accounts[0].id, "0001")

        c.get_balances = MagicMock(
            return_value=(
                200,
                {
                    "stock": {"totalCash": 10},
                    "bond": {"totalValue": 2},
                    "egg": {"totalValue": 3},
                },
            )
        )
        st, bal = c.accounts.balances(typed=True)
        self.assertIsInstance(bal, AccountBalanceResponse)
        self.assertEqual(bal.bond.total_value, 2)

        c.get_order_detail = MagicMock(
            return_value=(200, {"id": 42, "symbol": "HPG", "quantity": 100})
        )
        st, order = c.orders.get("42", typed=True)
        self.assertIsInstance(order, OrderItem)
        self.assertEqual(order.id, "42")

        c.get_orders = MagicMock(
            return_value=(
                200,
                {
                    "orders": [{"id": "1", "symbol": "X"}],
                    "pageIndex": 0,
                    "pageSize": 50,
                    "totalRecords": 1,
                },
            )
        )
        st, orders = c.orders.list(typed=True)
        self.assertIsInstance(orders, GetOrdersResponse)
        self.assertEqual(orders.total_records, 1)

    def test_typed_ws_callback_wrapper(self):
        got = []

        def on_ohlc(payload):
            got.append(payload)

        wrapped = _maybe_typed_ws_cb(on_ohlc, "ohlc_closed", typed=True)
        wrapped(
            {
                "T": "bc",
                "symbol": "VN30F1M",
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.5,
            }
        )
        self.assertEqual(len(got), 1)
        self.assertIsInstance(got[0], StreamOhlc)
        self.assertEqual(got[0].symbol, "VN30F1M")

        got_order = []
        wrapped_o = _maybe_typed_ws_cb(
            lambda p: got_order.append(p), "order_event", typed=True
        )
        wrapped_o({"T": "o", "id": "99", "symbol": "HPG", "status": "New"})
        self.assertIsInstance(got_order[0], StreamOrder)

    def test_enums(self):
        self.assertEqual(BoardId.ROUND_LOT.value, "G1")
        self.assertEqual(MarketType.__args__[0], "STOCK")  # type: ignore[attr-defined]


class TestOfficialSdkVendor(unittest.TestCase):
    def test_dnse_sdk_present_pydantic_vendor_removed(self):
        self.assertTrue((ROOT / "dnse_sdk" / "dnse" / "__init__.py").is_file())
        self.assertFalse((ROOT / "dnse_pydantic").exists())
        self.assertFalse((ROOT / "dnse" / "__init__.py").exists())
        from dnse_sdk.dnse import DNSEClient

        self.assertTrue(hasattr(DNSEClient, "get_accounts"))


if __name__ == "__main__":
    unittest.main()
