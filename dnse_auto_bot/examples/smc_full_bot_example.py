#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
================================================================================
DNSE Auto Bot — FULL EXAMPLE: Smart Money Concepts (LQ Sweep → OB Retest)
================================================================================

Mục đích
--------
Ví dụ *đầy đủ* hướng dẫn xây auto-bot phái sinh DNSE bằng ``dnse_auto_bot``
với custom strategy SMC giống mô hình trong ``atk-bot/live_trade.py``:

  Liquidity Sweep → tìm Order Block trước sweep → retest OB → vào lệnh
  kèm SL/TP cấu trúc (OB ± ATR buffer, RR mặc định 2.0).

File này **không** copy nguyên CCXT/Binance stack của atk-bot; nó map logic
tín hiệu SMC vào contract ``Strategy`` của dnse_auto_bot và bật toàn bộ
tính năng engine (gates, risk, OMS, paper, reconcile, alerts, metrics…).

Chạy
----
  # Paper (an toàn, REST thật + fill giả lập) + verify pipeline
  python dnse_auto_bot/examples/smc_full_bot_example.py paper

  # Chỉ verify (assert data/signal/risk/position pipeline) rồi thoát
  python dnse_auto_bot/examples/smc_full_bot_example.py verify

  # Smoke API (LO xa + cancel) — email OTP + (nên) đủ ký quỹ
  python dnse_auto_bot/examples/smc_full_bot_example.py smoke

  # Live forever (tiền thật — ~35–40M remainSecure / qmax≥1 + hiểu risk)
  python dnse_auto_bot/examples/smc_full_bot_example.py forever

Env (live / smoke)
------------------
  EMAIL_ADDRESS / EMAIL_PASSWORD   — IMAP OTP (bắt buộc; không dùng TRADING_TOKEN)
  BOT_USE_EXCHANGE_TP_SL=1|0       — mặc định live: nested pnl-configs + GET verify
  BOT_QTY=1

Sơ đồ hệ thống (thành phần ↔ tương tác)
--------------------------------------

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                         .env  +  configs/smc_*.json                     │
│     (api-key, EMAIL_*, risk, symbols, smc params, use_exchange_tp_sl)   │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ load_config()
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                     DerivativeAutoBot (engine/bot.py)                   │
│  run() / run_forever()                                                  │
│    ├─ TokenManager   email OTP → IMAP → create_trading_token            │
│    ├─ SessionWatch calendar+clock+soft session API → wait / resume forever │
│    ├─ MarketGates    allowlist, session, tradable, quote age            │
│    ├─ PortfolioRisk  daily loss, drawdown, spread, qty, affordable      │
│    ├─ PositionRisk   trail / time-stop (hard SL/TP deferred nếu         │
│    │                 use_exchange_tp_sl — exchange giữ hard exits)      │
│    ├─ Strategy       SmcLqObStrategy.evaluate(ctx)  [max_context_bars]  │
│    ├─ Execution / OMS Intent→Ack→Filled/Rejected/Timeout                │
│    ├─ PaperBroker | live DerivativeTrading → DNSE OpenAPI               │
│    ├─ set_tp_sl_position  nested takeProfit/stopLoss + GET verify       │
│    ├─ Reconcile      soft-fail get_orders/positions; retry TP/SL        │
│    └─ Alerts / Metrics / health.json / journal.csv / oms_intents.jsonl  │
└─────────────────────────────────────────────────────────────────────────┘
```

Logic flow tín hiệu SMC (algorithm)
-----------------------------------

```text
OHLC DNSE (symbolType VN30F1M)
        │
        ▼
  swing_highs_lows ──► Order Blocks (OB) + Liquidity pools
        │
        ▼
  [Sweep] Liquidity==+1 (quét high)  → arm SHORT setup
          Liquidity==-1 (quét low)   → arm LONG setup
        │
        ▼
  Tìm OB credible *trước* sweep (bearish OB cho SHORT / bullish cho LONG)
        │
        ▼
  Chờ retest OB (touch rồi reject đóng ngoài zone)
        │                         ╲ continuation / timeout → cancel setup
        ▼
  Entry @ open bar xác nhận
     LONG:  SL = OB_bottom − ATR*sl_mult ; TP = entry + RR*(entry−SL)
     SHORT: SL = OB_top + ATR*sl_mult    ; TP = entry − RR*(SL−entry)
        │
        ▼
  TradeSignal(BUY|SELL, stop_loss, take_profit)
        │
        ▼
  Bot: PortfolioRisk → OMS/Paper → fill
        │
        ├─ live + use_exchange_tp_sl:
        │     POST pnl-configs (delta từ averagePrice) → GET verify
        │     PositionRisk chỉ trail / time-stop
        └─ paper / use_exchange_tp_sl=false:
              PositionRisk poll hard SL/TP đến CLOSE
```

Điều kiện chặn lệnh (gates & risk)
----------------------------------
- ``symbol_allowlist`` không chứa mã → gate_block
- ``closed_bar_only`` + cùng bar_time → waiting_new_bar
- ``min_bars`` / ``min_strategy_bars`` → warmup
- kill daily loss / drawdown / remote KILL file → flatten (nếu bật)
- ``require_affordable`` (live) → chặn khi qmax < qty (~35–40M / 1 lot VN30)
- OMS ``max_places_per_hour`` / timeout / chase
- Soft-fail orders/positions: HTTP 400 không kill eval loop

Ánh xạ tính năng dnse_auto_bot dùng trong example
-------------------------------------------------
| Tính năng              | Module                         | Cách dùng trong example        |
|------------------------|--------------------------------|--------------------------------|
| Config JSON + env      | engine/config.py               | configs/smc_paper|live.json    |
| Strategy registry      | engine/registry.py             | @register("smc_lq_ob")         |
| Custom strategy        | strategies/smc_lq_ob.py        | SmcLqObStrategy                |
| Market gates           | engine/market_gates.py         | allowlist VN30F1M              |
| Portfolio risk         | risk.py                        | conservative + overrides       |
| Position SL/TP         | engine/position_risk.py        | signal brackets / trail        |
| Exchange TP/SL         | sdk set_tp_sl_position         | nested schema + verify (live)  |
| OMS                    | engine/oms.py                  | live/smoke place path          |
| Paper broker           | engine/paper_broker.py         | mode=paper                     |
| Backtest parity        | engine/backtest.py             | verify step                    |
| Token lifecycle        | engine/token_manager.py        | email OTP only (live/smoke)    |
| Soft-fail snapshot     | sdk/trading.py                 | get_orders/positions           |
| Alerts / metrics       | engine/alerts.py, metrics.py   | health + metrics.prom          |
| Reconcile / kill       | bot.reconcile_exchange, KILL   | retry exchange TP/SL           |
| Forever loops          | run_forever                    | eval/reconcile/ws/token        |

"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional

warnings.filterwarnings("ignore")

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(REPO_ROOT / ".env")

from dnse_auto_bot import (
    DNSEClientV2,
    DerivativeAutoBot,
    DerivativeTrading,
    PortfolioRiskConfig,
    RiskProfile,
    create_strategy,
    load_config,
    run_backtest,
)
from dnse_auto_bot.engine.market_gates import MarketGateConfig, evaluate_market_gates
from dnse_auto_bot.engine.position_risk import PositionRiskEngine
from dnse_auto_bot.strategies.smc_lq_ob import (
    SmcLqObStrategy,
    build_smc_frame,
    ohlc_context_to_frame,
    simulate_lq_ob_last_entry,
)
from dnse_auto_bot.strategy import StrategyContext, TradeSignal

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("smc_full_example")

SMC_PAPER_CFG = PKG_ROOT / "configs" / "smc_paper.json"
SMC_LIVE_CFG = PKG_ROOT / "configs" / "smc_live.json"
RESULTS_PATH = PKG_ROOT / "examples" / "smc_full_bot_results.json"
VERIFY_PATH = PKG_ROOT / "examples" / "smc_full_bot_verify.json"


# ---------------------------------------------------------------------------
# Helpers — giải thích từng bước xây bot
# ---------------------------------------------------------------------------
def build_engine_config(mode: str, *, forever: bool = False) -> Any:
    """
    Bước 1 — Load config SMC.

    - Paper/verify → ``configs/smc_paper.json``
    - Live/forever/smoke → ``configs/smc_live.json`` rồi ghi đè mode
    - Env (BOT_*, DERIV_SYMBOL, …) vẫn apply qua ``load_config``
    """
    base = SMC_LIVE_CFG if mode in {"live", "smoke"} or forever else SMC_PAPER_CFG
    overrides: Dict[str, Any] = {
        "runtime_dir": str(PKG_ROOT / "runtime" / "smc_example"),
        "results_path": str(RESULTS_PATH),
        "use_instance_lock": False,
    }
    if forever:
        overrides["mode"] = "live"
        overrides["enable_websocket"] = os.getenv("BOT_ENABLE_WS", "1") not in {"0", "false"}
        overrides["obtain_token"] = True  # email OTP → IMAP → trading token
        overrides["use_exchange_tp_sl"] = True
    elif mode:
        overrides["mode"] = mode
    if mode == "paper" or mode == "verify":
        overrides["obtain_token"] = False
        overrides["enable_websocket"] = False
        overrides["use_exchange_tp_sl"] = False
    if mode in {"live", "smoke"}:
        overrides["obtain_token"] = True
        if os.getenv("BOT_USE_EXCHANGE_TP_SL", "").strip().lower() not in {"0", "false", "no"}:
            overrides["use_exchange_tp_sl"] = True
    cfg = load_config(base, overrides=overrides)
    # CLI forever/live must win over BOT_MODE=paper in .env
    if forever:
        cfg.mode = "live"
        cfg.obtain_token = True
        cfg.use_exchange_tp_sl = True
        if os.getenv("BOT_ENABLE_WS", "1").strip().lower() not in {"0", "false", "no"}:
            cfg.enable_websocket = True
        cfg.wait_for_session = True
    elif mode in {"live", "smoke"}:
        cfg.mode = mode
        cfg.obtain_token = True
    elif mode in {"paper", "verify"}:
        cfg.mode = "paper" if mode == "paper" else cfg.mode
    return cfg


def build_portfolio_risk(cfg) -> PortfolioRiskConfig:
    """
    Bước 2 — Portfolio risk từ profile + overrides trong JSON.

    Đây là lớp *pre-trade / kill-switch* (khác OrderRiskConfig trên SDK).
    """
    try:
        risk = PortfolioRiskConfig.from_profile(
            RiskProfile(cfg.risk_profile),
            **(cfg.risk_overrides or {}),
        )
    except Exception:
        risk = PortfolioRiskConfig.from_profile(RiskProfile.CONSERVATIVE)
    if os.getenv("BOT_QTY"):
        risk.default_quantity = int(os.getenv("BOT_QTY", "1"))
    return risk


def build_bot(mode: str, *, forever: bool = False) -> DerivativeAutoBot:
    """
    Bước 3 — Lắp bot đầy đủ.

    Strategy được resolve từ registry tên ``smc_lq_ob`` (hoặc per-symbol
    strategy trong config). Không cần truyền strategy thủ công trừ khi muốn
    inject instance custom.
    """
    cfg = build_engine_config(mode, forever=forever)
    risk = build_portfolio_risk(cfg)
    # Force-register / create to prove custom strategy path
    strat = create_strategy("smc_lq_ob", cfg.strategy.params)
    bot = DerivativeAutoBot(cfg, strategy=strat, portfolio_risk=risk)
    return bot


def explain_context_pipeline(trader: DerivativeTrading, symbol: str = "VN30F1M") -> Dict[str, Any]:
    """
    Bước 4 — Minh họa luồng DATA: REST snapshot + OHLC → StrategyContext.

    Hàm này *không* đặt lệnh; chỉ chứng minh data path giống bot._evaluate_symbol.
    """
    resolved = trader.resolve(symbol)
    snap = trader.snapshot(symbol)
    ohlc = trader.get_ohlc(symbol, resolution="5", lookback_days=10)
    ctx = StrategyContext(
        symbol=symbol,
        contract=resolved.contract,
        trading=resolved.trading,
        resolution="5",
        ohlc=ohlc,
        last_price=snap.get("last_price"),
        quote=snap.get("quote"),
        trade=snap.get("trade"),
        positions=snap.get("positions") or [],
        orders=snap.get("orders") or [],
        balances=snap.get("balances"),
        session=snap.get("session"),
        bar_index=len(ohlc.get("c") or []) - 1,
        bar_time=int((ohlc.get("t") or [0])[-1]) if ohlc.get("t") else None,
    )
    return {
        "resolved": resolved.to_dict(),
        "n_ohlc_bars": len(ohlc.get("c") or []),
        "last_price": ctx.last_price,
        "remain_secure": (snap.get("balances") or {}).get("remain_secure"),
        "n_positions": len(ctx.positions),
        "session_present": bool(snap.get("session")),
        "ctx_bar_time": ctx.bar_time,
        "ohlc_tail_close": list(ohlc.get("c") or [])[-3:],
    }


def explain_signal_pipeline(ctx: StrategyContext, params: Optional[Dict] = None) -> Dict[str, Any]:
    """
    Bước 5 — Minh họa luồng TÍN HIỆU SMC thuần (không qua bot).

    1) ohlc → DataFrame
    2) build_smc_frame (swing/OB/liquidity/ATR)
    3) simulate_lq_ob_last_entry
    4) SmcLqObStrategy.evaluate → TradeSignal
    """
    strat = SmcLqObStrategy(**(params or {}))
    df = ohlc_context_to_frame(ctx)
    frame = build_smc_frame(df, strat.params) if len(df) else df
    raw_entry = simulate_lq_ob_last_entry(frame, strat.params) if len(frame) else None
    signal = strat.evaluate(ctx)
    return {
        "n_bars": len(df),
        "raw_entry_on_last_bar": raw_entry,
        "signal": signal.to_dict(),
        "strategy_debug": strat.last_debug,
        "has_sl_tp": bool(signal.stop_loss is not None or signal.take_profit is not None),
        "is_entry": signal.is_entry,
        "is_flat": signal.is_flat,
    }


def explain_risk_and_position(signal: TradeSignal, last_price: float) -> Dict[str, Any]:
    """
    Bước 6 — Minh họa PositionRiskEngine: đăng ký bracket và kích hoạt SL.

    Khi bot live/paper fill entry, nó gọi ``register_from_signal``.
    Mỗi vòng sau, ``check()`` có thể emit CLOSE trước strategy entry mới.
    """
    eng = PositionRiskEngine()
    out: Dict[str, Any] = {"registered": False, "sl_hit": None}
    if signal.is_entry and signal.side:
        eng.register_from_signal(
            symbol="VN30F1M",
            side=signal.side,
            quantity=1,
            entry_price=float(signal.price or last_price),
            signal=signal,
        )
        out["registered"] = True
        out["bracket"] = eng.brackets["VN30F1M"].to_dict()
        # Probe: price xuyên SL
        if signal.stop_loss is not None:
            probe = float(signal.stop_loss) - 0.2 if signal.action == "BUY" else float(signal.stop_loss) + 0.2
            hit = eng.check("VN30F1M", last_price=probe)
            out["sl_hit"] = hit.to_dict() if hit else None
    return out


def explain_gates(symbol: str = "VN30F1M") -> Dict[str, Any]:
    """Bước 7 — Market gates (allowlist / session soft)."""
    ok = evaluate_market_gates(
        symbol=symbol,
        session={"status": "CONTINUOUS"},
        is_tradable=True,
        quote={"bid": 1, "ask": 2},
        cfg=MarketGateConfig(
            require_session=False,
            require_tradable=True,
            symbol_allowlist=["VN30F1M"],
        ),
    )
    blocked = evaluate_market_gates(
        symbol="HPG",
        cfg=MarketGateConfig(require_session=False, symbol_allowlist=["VN30F1M"]),
    )
    return {"allow_vn30": ok.__dict__, "block_hpg": blocked.__dict__}


# ---------------------------------------------------------------------------
# Verify — xác nhận pipeline ổn định với DNSE thật (paper)
# ---------------------------------------------------------------------------
def run_verify() -> Dict[str, Any]:
    """
    Chạy checklist xác nhận:

    [A] Kết nối DNSE + resolve contract
    [B] Data OHLC/snapshot → context
    [C] SMC signal path (HOLD hoặc ENTRY đều hợp lệ)
    [D] Position risk bracket khi có entry (synthetic nếu không có tín hiệu)
    [E] Market gates
    [F] Backtest trên OHLC thật
    [G] Bot paper 1–2 loops (gates/risk/oms/paper wired)
    [H] Nested pnl-config body (exchange TP/SL schema)
    [I] Affordability peek (remainSecure / qmax) — soft info
    """
    report: Dict[str, Any] = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": {}}
    trader = DerivativeTrading(default_symbol="VN30F1M")

    # A
    resolved = trader.resolve("VN30F1M")
    report["checks"]["A_resolve"] = {
        "ok": bool(resolved.contract),
        "contract": resolved.contract,
        "trading": resolved.trading,
    }
    assert resolved.contract, "resolve failed"

    # B
    data = explain_context_pipeline(trader)
    report["checks"]["B_data"] = {**data, "ok": data["n_ohlc_bars"] >= 50}
    assert data["n_ohlc_bars"] >= 50, "need enough OHLC bars for SMC"

    # Rebuild ctx for signal
    ohlc = trader.get_ohlc("VN30F1M", resolution="5", lookback_days=10)
    snap = trader.snapshot("VN30F1M")
    ctx = StrategyContext(
        symbol="VN30F1M",
        contract=resolved.contract,
        trading=resolved.trading,
        resolution="5",
        ohlc=ohlc,
        last_price=snap.get("last_price"),
        quote=snap.get("quote"),
        positions=snap.get("positions") or [],
        balances=snap.get("balances"),
        session=snap.get("session"),
        bar_index=len(ohlc.get("c") or []) - 1,
        bar_time=int((ohlc.get("t") or [0])[-1]) if ohlc.get("t") else None,
    )

    # C
    sig_info = explain_signal_pipeline(ctx, {"min_bars": 80, "risk_reward_ratio": 2.0})
    report["checks"]["C_signal"] = {
        "ok": sig_info["signal"]["action"] in {"BUY", "SELL", "HOLD"},
        **sig_info,
    }
    assert report["checks"]["C_signal"]["ok"]

    # D — nếu không có entry thật, tạo synthetic BUY để test position risk
    from dnse_auto_bot.strategy import ACTION_BUY

    live_sig = TradeSignal(
        action=sig_info["signal"]["action"],
        reason=sig_info["signal"]["reason"],
        price=sig_info["signal"].get("price"),
        stop_loss=sig_info["signal"].get("stop_loss"),
        take_profit=sig_info["signal"].get("take_profit"),
        meta=sig_info["signal"].get("meta") or {},
    )
    if not live_sig.is_entry:
        px = float(ctx.last_price or (ohlc.get("c") or [1900])[-1])
        live_sig = TradeSignal(
            action=ACTION_BUY,
            reason="synthetic_for_risk_demo",
            price=px,
            stop_loss=round(px - 5, 1),
            take_profit=round(px + 10, 1),
        )
    risk_info = explain_risk_and_position(live_sig, float(ctx.last_price or 1900))
    report["checks"]["D_position_risk"] = {
        "ok": bool(risk_info.get("registered")) and bool(risk_info.get("sl_hit")),
        **risk_info,
    }
    assert report["checks"]["D_position_risk"]["ok"], "position risk SL must trigger on probe"

    # E
    gates = explain_gates()
    report["checks"]["E_gates"] = {
        "ok": gates["allow_vn30"]["ok"] and not gates["block_hpg"]["ok"],
        **gates,
    }
    assert report["checks"]["E_gates"]["ok"]

    # F backtest
    bt = run_backtest(
        create_strategy("smc_lq_ob", {"min_bars": 80, "risk_reward_ratio": 2.0}),
        symbol="VN30F1M",
        contract=resolved.contract,
        ohlc=ohlc,
        fee_points=0.05,
        min_bars=80,
        closed_bar_only=True,
    )
    report["checks"]["F_backtest"] = {
        "ok": bt.bars > 0,
        "bars": bt.bars,
        "signals": bt.signals,
        "fills": bt.fills,
        "winrate": bt.winrate,
        "max_drawdown": bt.max_drawdown,
        "realized_pnl_points": bt.realized_pnl_points,
    }
    assert bt.bars > 0

    # G paper bot loops
    bot = build_bot("paper")
    bot.state_store.state.last_bar_time = None
    bot.state_store.save()
    bot_report = bot.run()
    loops = bot_report.get("loops") or []
    last = loops[-1] if loops else {}
    report["checks"]["G_paper_bot"] = {
        "ok": len(loops) >= 1,
        "n_loops": len(loops),
        "signal": last.get("signal"),
        "execution": last.get("execution"),
        "gate": last.get("gate"),
        "kill": last.get("kill"),
        "metrics": bot.metrics.snapshot(),
        "oms": bot.oms.stats(),
        "paper": bot.paper.snapshot(),
        "position_risk_dump": bot.position_risk.dump(),
    }
    assert len(loops) >= 1

    # H — nested OpenAPI TP/SL body (same builder live bot uses after fill)
    px = float(ctx.last_price or (ohlc.get("c") or [1900])[-1])
    nested = DNSEClientV2.build_pnl_config_body(
        entry_price=px,
        side="NB",
        stop_loss=round(px - 5, 1),
        take_profit=round(px + 10, 1),
        take_profit_enabled=True,
        stop_loss_enabled=True,
        trailing_enabled=False,
    )
    tp = nested.get("takeProfit") or {}
    sl = nested.get("stopLoss") or {}
    report["checks"]["H_nested_pnl_config"] = {
        "ok": (
            isinstance(tp, dict)
            and isinstance(sl, dict)
            and tp.get("enabled") is True
            and sl.get("enabled") is True
            and tp.get("strategy") == "DELTA_PRICE"
            and sl.get("strategy") == "DELTA_PRICE"
            and float(tp.get("deltaPrice") or 0) > 0
            and float(sl.get("deltaPrice") or 0) > 0
        ),
        "body": nested,
        "note": "Live bot posts this shape then GET-verifies when use_exchange_tp_sl=true",
    }
    assert report["checks"]["H_nested_pnl_config"]["ok"]

    # I — affordability (informational; paper verify still OK if qmax=0)
    try:
        bal = trader.get_balances()
        remain = int(bal.get("remain_secure") or 0)
        ppse = trader.get_ppse("VN30F1M", price=px)
        qmax = int(ppse.get("qmax_buy") or 0)
        report["checks"]["I_affordability"] = {
            "ok": True,
            "remain_secure": remain,
            "qmax_buy": qmax,
            "live_ready_hint": qmax >= 1 and remain >= 30_000_000,
            "note": "1 VN30 lot typically needs ~35–40M remainSecure; qmax=0 is OK for paper/verify",
        }
    except Exception as exc:
        report["checks"]["I_affordability"] = {"ok": True, "soft_error": str(exc)}

    report["all_ok"] = all(c.get("ok") for c in report["checks"].values())
    VERIFY_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


def print_verify_summary(report: Dict[str, Any]) -> None:
    print("\n========== SMC FULL EXAMPLE — VERIFY SUMMARY ==========")
    for name, chk in (report.get("checks") or {}).items():
        flag = "PASS" if chk.get("ok") else "FAIL"
        print(f"  [{flag}] {name}")
    print(f"ALL_OK = {report.get('all_ok')}")
    print(f"Wrote  {VERIFY_PATH}")
    c = report.get("checks", {})
    if "C_signal" in c:
        sig = c["C_signal"].get("signal") or {}
        print(f"Signal action={sig.get('action')} reason={sig.get('reason')}")
    if "F_backtest" in c:
        print(
            f"Backtest bars={c['F_backtest'].get('bars')} signals={c['F_backtest'].get('signals')} "
            f"fills={c['F_backtest'].get('fills')} wr={c['F_backtest'].get('winrate')}"
        )
    if "G_paper_bot" in c:
        print(f"Paper loops={c['G_paper_bot'].get('n_loops')} exec={c['G_paper_bot'].get('execution')}")
    if "H_nested_pnl_config" in c:
        print(f"Nested TP/SL schema ok={c['H_nested_pnl_config'].get('ok')}")
    if "I_affordability" in c:
        aff = c["I_affordability"]
        print(
            f"Afford remainSecure={aff.get('remain_secure')} qmaxBuy={aff.get('qmax_buy')} "
            f"live_ready≈{aff.get('live_ready_hint')}"
        )
    print("=======================================================\n")


# ---------------------------------------------------------------------------
# Main modes
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="DNSE SMC full bot example")
    parser.add_argument(
        "mode",
        nargs="?",
        default="verify",
        choices=["verify", "paper", "smoke", "live", "forever"],
        help="verify|paper|smoke|live|forever (default verify)",
    )
    args = parser.parse_args(argv)
    mode = args.mode

    log.info("SMC full example mode=%s", mode)
    log.info("Strategy module: dnse_auto_bot.strategies.smc_lq_ob (registry name smc_lq_ob)")

    if mode == "verify":
        report = run_verify()
        print_verify_summary(report)
        return 0 if report.get("all_ok") else 1

    forever = mode == "forever"
    bot = build_bot("live" if forever else mode, forever=forever)
    log.info(
        "Bot ready strategy=%s symbols=%s mode=%s risk=%s "
        "obtain_token=%s use_exchange_tp_sl=%s require_affordable=%s",
        getattr(bot.strategy, "name", type(bot.strategy).__name__),
        [s.symbol for s in bot.config.enabled_symbols()],
        bot.config.mode,
        bot.portfolio_cfg.profile.value,
        bot.config.obtain_token,
        bot.config.use_exchange_tp_sl,
        bot.portfolio_cfg.require_affordable,
    )

    # One-shot data/signal peek before run
    try:
        peek = explain_context_pipeline(bot.trader, bot.config.symbol)
        log.info(
            "Data peek bars=%s last=%s contract=%s",
            peek["n_ohlc_bars"],
            peek["last_price"],
            peek["resolved"].get("contract"),
        )
    except Exception as exc:
        log.warning("Data peek failed: %s", exc)

    try:
        if forever:
            asyncio.run(bot.run_forever())
        else:
            bot.state_store.state.last_bar_time = None
            bot.state_store.save()
            bot.run()
    except KeyboardInterrupt:
        bot.request_stop()
        log.info("Interrupted — graceful stop")
        return 0
    except Exception as exc:
        log.exception("Bot failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
