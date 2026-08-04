#!/usr/bin/env python3
"""
CLI entry for DNSE DerivativeAutoBot.

Examples
--------
  python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
  python dnse_auto_bot/examples/derivative_auto_trade_bot.py smoke
  python dnse_auto_bot/examples/derivative_auto_trade_bot.py live
  python dnse_auto_bot/examples/derivative_auto_trade_bot.py forever

Env
---
  BOT_CONFIG=path/to/config.json
  DERIV_SYMBOL=VN30F1M
  BOT_MODE=paper|live|smoke|forever
  BOT_RISK_PROFILE=conservative|balanced|aggressive|fixed_qty|custom
  EMA_FAST=9 EMA_SLOW=21
  BOT_STRATEGY=ema|hold
  BOT_POLL_SECONDS=60
  BOT_MAX_LOOPS=1
  BOT_ENABLE_WS=1

Live/smoke always uses: send_email_otp → IMAP OTP → trading token
(requires EMAIL_ADDRESS / EMAIL_PASSWORD in .env).
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(REPO_ROOT / ".env")

from dnse_auto_bot import DerivativeAutoBot, PortfolioRiskConfig, RiskProfile, load_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("deriv_bot_cli")


def main() -> int:
    forever = False
    mode_arg = None
    if len(sys.argv) > 1:
        arg = sys.argv[1].strip().lower()
        if arg == "forever":
            forever = True
            mode_arg = "live"
        elif arg in {"paper", "live", "smoke"}:
            mode_arg = arg

    overrides = {}
    if mode_arg:
        overrides["mode"] = mode_arg
    overrides["runtime_dir"] = str(PKG_ROOT / "runtime")
    overrides["results_path"] = str(PKG_ROOT / "examples" / "derivative_auto_trade_results.json")

    cfg = load_config(overrides=overrides)
    if forever:
        cfg.mode = "live"

    try:
        risk = PortfolioRiskConfig.from_profile(RiskProfile(cfg.risk_profile))
    except Exception:
        risk = PortfolioRiskConfig.from_profile(RiskProfile.BALANCED)

    if os.getenv("BOT_QTY"):
        risk.default_quantity = int(os.getenv("BOT_QTY", "1"))
    if os.getenv("BOT_MAX_QTY"):
        risk.max_quantity_per_order = int(os.getenv("BOT_MAX_QTY", "1"))
    if os.getenv("BOT_REQUIRE_AFFORDABLE", "").strip().lower() in {"0", "false", "no"}:
        risk.require_affordable = False

    bot = DerivativeAutoBot(cfg, portfolio_risk=risk)
    log.info(
        "Starting strategy=%s profile=%s symbols=%s mode=%s forever=%s",
        getattr(bot.strategy, "name", type(bot.strategy).__name__),
        risk.profile.value,
        [s.symbol for s in cfg.enabled_symbols()],
        cfg.mode,
        forever,
    )
    try:
        if forever:
            asyncio.run(bot.run_forever())
        else:
            bot.run()
    except KeyboardInterrupt:
        bot.request_stop()
        log.info("Interrupted")
        return 0
    except Exception as exc:
        log.exception("Bot failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
