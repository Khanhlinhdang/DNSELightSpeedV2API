#!/usr/bin/env python3
"""
Run live DNSE suite (Tier A/B) + unit tests and write results JSON.

Usage (from repo root):
  python dnse_auto_bot/tests/run_live_suite.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

OUT = ROOT / "dnse_auto_bot" / "examples" / "live_suite_results.json"


def _run_suite(name: str, pattern: str) -> dict:
    loader = unittest.TestLoader()
    start = time.time()
    suite = loader.discover(
        str(ROOT / "dnse_auto_bot" / "tests"),
        pattern=pattern,
    )
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return {
        "name": name,
        "tests": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "ok": result.wasSuccessful(),
        "elapsed_sec": round(time.time() - start, 3),
        "failure_details": [
            {"test": str(t), "msg": str(m).splitlines()[-1][:300]} for t, m in result.failures
        ],
        "error_details": [
            {"test": str(t), "msg": str(m).splitlines()[-1][:300]} for t, m in result.errors
        ],
    }


def main() -> int:
    report = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "has_keys": bool(os.getenv("api-key") or os.getenv("API_KEY")),
        "tiers": [],
    }
    report["tiers"].append(_run_suite("unit_core", "test_engine_core.py"))
    report["tiers"].append(_run_suite("unit_live_ready", "test_live_ready_modules.py"))
    report["tiers"].append(_run_suite("live_integration", "test_live_dnse_integration.py"))

    # Tier C light: backtest on live OHLC + short paper
    tier_c = {"name": "tier_c_regression", "ok": True, "steps": []}
    try:
        from dnse_auto_bot import DerivativeTrading, create_strategy, run_backtest, load_config, DerivativeAutoBot

        trader = DerivativeTrading(default_symbol="VN30F1M")
        ohlc = trader.get_ohlc("VN30F1M", resolution="5", lookback_days=5)
        bt = run_backtest(
            create_strategy("ema_with_bracket", {"fast": 9, "slow": 21, "sl_points": 5, "tp_points": 8}),
            symbol="VN30F1M",
            contract=trader.contract_of("VN30F1M"),
            ohlc=ohlc,
            fee_points=0.05,
            min_bars=30,
        )
        tier_c["steps"].append({"backtest": bt.to_dict()})
        cfg = load_config(
            overrides={
                "mode": "paper",
                "max_loops": 1,
                "enable_websocket": False,
                "obtain_token": False,
                "use_instance_lock": False,
                "require_session": False,
                "strategy": {"name": "ema_with_bracket", "params": {"fast": 9, "slow": 21}},
                "runtime_dir": str(ROOT / "dnse_auto_bot" / "runtime" / "live_suite"),
                "results_path": str(ROOT / "dnse_auto_bot" / "examples" / "live_suite_tier_c.json"),
            }
        )
        bot = DerivativeAutoBot(cfg)
        bot.state_store.state.last_bar_time = None
        bot.state_store.save()
        paper_report = bot.run()
        tier_c["steps"].append({"paper_loops": len(paper_report.get("loops") or [])})
    except Exception as exc:
        tier_c["ok"] = False
        tier_c["error"] = str(exc)
    report["tiers"].append(tier_c)
    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["all_ok"] = all(t.get("ok") for t in report["tiers"])

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"all_ok": report["all_ok"], "out": str(OUT)}, indent=2))
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
