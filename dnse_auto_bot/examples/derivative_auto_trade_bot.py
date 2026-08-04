#!/usr/bin/env python3
"""
CLI entry for DNSE DerivativeAutoBot (EMA / hold / smc_lq_ob / …).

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
  BOT_STRATEGY=ema|ema_with_bracket|smc_lq_ob|hold
  EMA_FAST=9 EMA_SLOW=21
  BOT_POLL_SECONDS=60
  BOT_MAX_LOOPS=1
  BOT_ENABLE_WS=1
  BOT_USE_EXCHANGE_TP_SL=1   # live: nested pnl-configs + GET verify (default on)
  BOT_QTY=1 BOT_MAX_QTY=1
  BOT_REQUIRE_AFFORDABLE=0   # only for intentional margin-bypass tests

Live / smoke token flow (no TRADING_TOKEN / SKIP_TOKEN shortcuts)
------------------------------------------------------------------
  send_email_otp → IMAP (EMAIL_ADDRESS / EMAIL_PASSWORD) → create_trading_token

Live notes
----------
  - ``use_exchange_tp_sl=true`` pushes SL/TP to DNSE after fill (averagePrice anchor).
  - Local PositionRisk keeps trailing / time-stop when exchange TP/SL is on.
  - ``get_orders`` / ``get_positions`` soft-fail so flaky 400s do not kill the loop.
  - 1 VN30 lot typically needs ~35–40M remainSecure (qmax≥1); 500k will gate out.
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


def _build_portfolio_risk(cfg) -> PortfolioRiskConfig:
    """Apply JSON risk_overrides + optional BOT_QTY / affordability env."""
    try:
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile(cfg.risk_profile),
            **(cfg.risk_overrides or {}),
        )
    except Exception:
        risk = PortfolioRiskConfig.from_profile(RiskProfile.BALANCED)
    if os.getenv("BOT_QTY"):
        risk.default_quantity = int(os.getenv("BOT_QTY", "1"))
    if os.getenv("BOT_MAX_QTY"):
        risk.max_quantity_per_order = int(os.getenv("BOT_MAX_QTY", "1"))
    if os.getenv("BOT_REQUIRE_AFFORDABLE", "").strip().lower() in {"0", "false", "no"}:
        risk.require_affordable = False
    return risk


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

    overrides: dict = {
        "runtime_dir": str(PKG_ROOT / "runtime"),
        "results_path": str(PKG_ROOT / "examples" / "derivative_auto_trade_results.json"),
    }
    if mode_arg:
        overrides["mode"] = mode_arg
    if forever or mode_arg in {"live", "smoke"}:
        overrides["obtain_token"] = True  # email OTP → IMAP → trading token
        # Exchange nested TP/SL unless explicitly disabled via env (applied in load_config).
        if os.getenv("BOT_USE_EXCHANGE_TP_SL", "").strip().lower() not in {"0", "false", "no"}:
            overrides["use_exchange_tp_sl"] = True
    if mode_arg == "paper":
        overrides["obtain_token"] = False
        overrides["use_exchange_tp_sl"] = False

    cfg = load_config(overrides=overrides)
    if forever:
        cfg.mode = "live"
        cfg.obtain_token = True

    risk = _build_portfolio_risk(cfg)
    bot = DerivativeAutoBot(cfg, portfolio_risk=risk)

    log.info(
        "Starting strategy=%s profile=%s symbols=%s mode=%s forever=%s "
        "obtain_token=%s use_exchange_tp_sl=%s require_affordable=%s",
        getattr(bot.strategy, "name", type(bot.strategy).__name__),
        risk.profile.value,
        [s.symbol for s in cfg.enabled_symbols()],
        cfg.mode,
        forever,
        cfg.obtain_token,
        cfg.use_exchange_tp_sl,
        risk.require_affordable,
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
