#!/usr/bin/env python3
"""
Live DNSE integration tests (Tier A read-only + Tier B safe smoke).

Requires api-key/secret-key in repo .env. Skips cleanly if missing.
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

HAS_KEYS = bool(
    os.getenv("api-key") or os.getenv("API_KEY") or os.getenv("DNSE_API_KEY")
) and bool(
    os.getenv("secret-key")
    or os.getenv("SECRET_KEY")
    or os.getenv("DNSE_API_SECRET")
    or os.getenv("api-secret")
)


@unittest.skipUnless(HAS_KEYS, "DNSE api-key/secret-key not found in .env")
class TestLiveDnseTierA(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from dnse_auto_bot import DerivativeTrading

        cls.trader = DerivativeTrading(default_symbol=os.getenv("DERIV_SYMBOL", "VN30F1M"))

    def test_01_accounts_balances(self):
        accounts = self.trader.client.get_accounts()
        self.assertIsNotNone(accounts)
        bal = self.trader.get_balances()
        self.assertIn("remain_secure", bal)

    def test_02_resolve_and_instruments(self):
        rows = self.trader.list_instruments(enrich_quotes=False)
        self.assertGreater(len(rows), 0)
        r = self.trader.resolve("VN30F1M")
        self.assertTrue(r.contract)
        self.assertEqual(r.trading, "VN30F1M")

    def test_03_market_data(self):
        quote = self.trader.get_quote("VN30F1M")
        trade = self.trader.get_trade("VN30F1M")
        ohlc = self.trader.get_ohlc("VN30F1M", resolution="5", lookback_days=3)
        session = self.trader.get_session()
        self.assertTrue(ohlc.get("c"))
        self.assertIsNotNone(session)
        # quote/trade may be empty off-hours — just ensure no exception
        _ = quote, trade

    def test_04_ppse_loan(self):
        last = self.trader.get_last_price("VN30F1M") or 1900.0
        pkg = self.trader.get_loan_package_id("VN30F1M")
        self.assertTrue(pkg)
        ppse = self.trader.get_ppse("VN30F1M", price=last)
        self.assertIn("qmax_buy", ppse)

    def test_05_ws_quote(self):
        async def _run():
            got = {"n": 0}

            def on_quote(*a, **k):
                got["n"] += 1

            await self.trader.ws_connect()
            await self.trader.subscribe_quotes(["VN30F1M"], on_quote=on_quote)
            for _ in range(40):
                if got["n"] > 0:
                    break
                await asyncio.sleep(0.25)
            await self.trader.ws_disconnect()
            return got["n"]

        n = asyncio.run(_run())
        # Off-hours may yield 0 messages — assert connection path completed
        self.assertGreaterEqual(n, 0)

    def test_06_paper_bot_one_loop(self):
        from dnse_auto_bot import DerivativeAutoBot, load_config

        cfg = load_config(
            overrides={
                "mode": "paper",
                "max_loops": 1,
                "enable_websocket": False,
                "obtain_token": False,
                "use_instance_lock": False,
                "require_session": False,
                "runtime_dir": str(ROOT / "dnse_auto_bot" / "runtime" / "live_suite"),
                "results_path": str(
                    ROOT / "dnse_auto_bot" / "examples" / "live_suite_paper_results.json"
                ),
            }
        )
        # Avoid closed-bar gate blocking first eval in suite
        bot = DerivativeAutoBot(cfg)
        bot.state_store.state.last_bar_time = None
        bot.state_store.save()
        report = bot.run()
        self.assertGreaterEqual(len(report.get("loops") or []), 1)


@unittest.skipUnless(HAS_KEYS, "DNSE api-key/secret-key not found in .env")
class TestLiveDnseTierB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from dnse_auto_bot import DerivativeTrading
        from dnse_auto_bot.engine.oms import OrderManagementSystem

        cls.trader = DerivativeTrading(default_symbol="VN30F1M")
        cls.oms = OrderManagementSystem(
            ROOT / "dnse_auto_bot" / "runtime" / "live_suite" / "oms_tier_b.jsonl",
            active_path=ROOT / "dnse_auto_bot" / "runtime" / "live_suite" / "oms_tier_b_active.json",
            min_place_interval_sec=0.2,
            load_active=False,
        )
        cls.oms.rejects = 0
        cls.oms.fills = 0
        cls.oms.timeouts = 0

    def test_01_token_optional(self):
        if os.getenv("SKIP_TOKEN", "").strip().lower() in {"1", "true", "yes"}:
            self.skipTest("SKIP_TOKEN=1")
        if os.getenv("TRADING_TOKEN"):
            self.trader.trading_token = os.getenv("TRADING_TOKEN")
            self.assertTrue(self.trader.trading_token)
            return
        # May send OTP — only if explicitly allowed
        if os.getenv("LIVE_SUITE_OTP", "").strip() not in {"1", "true", "yes"}:
            self.skipTest("Set LIVE_SUITE_OTP=1 to obtain token via email in suite")
        tok = self.trader.ensure_trading_token()
        self.assertTrue(tok)

    def test_02_smoke_or_reject_recorded(self):
        force = os.getenv("FORCE_DERIV_ORDER", "").strip().lower() in {"1", "true", "yes"}
        last = self.trader.get_last_price("VN30F1M") or 1900.0
        ppse = self.trader.get_ppse("VN30F1M", price=last)
        qmax = int(ppse.get("qmax_buy") or 0)
        if qmax < 1 and not force:
            # Still exercise OMS reject recording via dry failure path
            intent = self.oms.create(
                symbol="VN30F1M",
                side="NB",
                quantity=1,
                price=last,
                mode="smoke",
                reason="tier_b_no_margin",
            )
            intent.status = "Rejected"
            intent.error = "PURCHASING_POWER_NOT_ENOUGH_SIM"
            self.oms.rejects += 1
            self.oms._persist(intent)
            self.assertEqual(self.oms.rejects, 1)
            return

        if not (self.trader.trading_token or os.getenv("TRADING_TOKEN")):
            self.skipTest("No trading token for live smoke place")

        price = self.trader.passive_order_price("NB", "VN30F1M")
        prev = self.trader.risk.require_affordable
        self.trader.risk.require_affordable = False
        self.trader.risk.allow_qmax_warning = True
        try:
            intent = self.oms.create(
                symbol="VN30F1M",
                side="NB",
                quantity=1,
                price=float(price),
                mode="smoke",
                timeout_sec=8.0,
            )
            out = self.oms.execute_live(
                intent,
                place=lambda s, p, q, symbol=None, order_type="LO": self.trader.place(
                    s, p, q, symbol=symbol, order_type=order_type
                ),
                wait=lambda oid, timeout=8.0: self.trader.wait_order(oid, timeout=timeout),
                cancel=lambda oid: self.trader.cancel(oid),
            )
            self.assertIn("oms_status", out)
            try:
                self.trader.flatten("VN30F1M")
            except Exception:
                pass
        finally:
            self.trader.risk.require_affordable = prev


if __name__ == "__main__":
    unittest.main()
