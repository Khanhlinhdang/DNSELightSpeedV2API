#!/usr/bin/env python3
"""Official dnse_sdk wiring + DNSEClientV2 changelog features."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dnse_sdk.dnse import DNSEClient, TradingClient
from dnse_sdk.dnse.api.common import DEFAULT_API_VERSION
import dnse_sdk.dnse as dnse_pkg
from dnse_auto_bot.sdk.hardened_ws import HardenedTradingClient


class TestOfficialDnseSdk(unittest.TestCase):
    def test_loads_dnse_sdk_package(self):
        self.assertTrue((ROOT / "dnse_sdk" / "dnse" / "__init__.py").is_file())
        self.assertIn("dnse_sdk", Path(dnse_pkg.__file__).resolve().as_posix())
        self.assertEqual(DEFAULT_API_VERSION, "2026-07-23")
        self.assertTrue(hasattr(DNSEClient, "get_expected_price"))
        self.assertTrue(hasattr(DNSEClient, "get_position_pnl_configs"))
        self.assertTrue(hasattr(DNSEClient, "post_position_pnl_configs"))
        self.assertTrue(hasattr(TradingClient, "subscribe_expected_price"))

    def test_hardened_ws_attrs(self):
        tc = HardenedTradingClient("k", "s", max_retries=0)
        self.assertEqual(tc.client_pong_interval, 90.0)
        self.assertEqual(tc.max_session_seconds, 7 * 3600)
        self.assertFalse(tc._retries_exhausted(9999))
        self.assertTrue(issubclass(HardenedTradingClient, type(tc).__mro__[1]))

    def test_v2_post_order_and_expected_price_dry(self):
        from dnse_auto_bot.sdk.client import DNSEClientV2

        c = DNSEClientV2(api_key="k", api_secret="s", raise_on_error=False)
        st, _ = c.post_order(
            {"accountNo": "000C", "symbol": "VN30F1M"},
            "token",
            market_type="DERIVATIVE",
            dry_run=True,
        )
        self.assertEqual(st, 0)
        st, _ = c.get_expected_price("VN30F1M", dry_run=True)
        self.assertEqual(st, 0)
        st, _ = c.get_orders(account_no="000C", market_type="DERIVATIVE", dry_run=True)
        self.assertEqual(st, 0)
        st, _ = c.get_pnl_configs_position("1", dry_run=True)
        self.assertEqual(st, 0)
        st, _ = c.get_position_pnl_configs("1", dry_run=True)
        self.assertEqual(st, 0)


if __name__ == "__main__":
    unittest.main()
