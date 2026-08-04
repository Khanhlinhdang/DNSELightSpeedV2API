#!/usr/bin/env python3
"""
DNSE derivative EMA walkthrough via ``DerivativeTrading`` (SDK layer).

Demonstrates recent dnse_auto_bot upgrades:
  - Email OTP only: send_email_otp → IMAP → create_trading_token
  - Soft-fail ``get_orders`` / ``get_positions`` (raise_on_error=False)
  - Nested OpenAPI TP/SL body (``build_pnl_config_body``) + set+verify on fill
  - Affordability / qmax gate before place

For the full engine (gates / OMS / paper / exchange TP/SL on fill), prefer:
  python dnse_auto_bot/examples/derivative_auto_trade_bot.py paper
  BOT_STRATEGY=ema_with_bracket python .../derivative_auto_trade_bot.py live

Safety defaults
---------------
  - quantity = 1
  - LO at floor (NB) / ceiling (NS) so fill probability is near zero
  - attempt place once even when qmax=0 to document live margin rejection
    (set FORCE_DERIV_ORDER=1 only if you intentionally want to keep going)

Env
---
  FORCE_DERIV_ORDER=1  — keep place path when qmax is 0 (still may reject)
  SKIP_LIVE_ORDER=1    — signal + account checks only (no OTP / no order)
  DERIV_SYMBOL / EMA_FAST / EMA_SLOW / OHLC_RESOLUTION / DERIV_QTY
  EMAIL_ADDRESS / EMAIL_PASSWORD  — required for live OTP (no TRADING_TOKEN shortcut)
"""
from __future__ import annotations

import json
import os
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

warnings.filterwarnings("ignore")
PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(REPO_ROOT / ".env")

from dnse_auto_bot import DNSEAPIError, OrderValidationError
from dnse_auto_bot import DNSEClientV2, DerivativeTrading, OrderRiskConfig, create_strategy
from dnse_auto_bot.strategy import StrategyContext

RESULTS: List[Dict[str, Any]] = []
OUT_PATH = PKG_ROOT / "examples" / "derivative_ema_results.json"

SYMBOL_TYPE = os.getenv("DERIV_SYMBOL", "VN30F1M")
EMA_FAST = int(os.getenv("EMA_FAST", "9"))
EMA_SLOW = int(os.getenv("EMA_SLOW", "21"))
OHLC_RESOLUTION = os.getenv("OHLC_RESOLUTION", "5")
OHLC_LOOKBACK_DAYS = int(os.getenv("OHLC_LOOKBACK_DAYS", "5"))
QTY = int(os.getenv("DERIV_QTY", "1"))
DEMO_SL_POINTS = float(os.getenv("DEMO_SL_POINTS", "5"))
DEMO_TP_POINTS = float(os.getenv("DEMO_TP_POINTS", "8"))


def log(name: str, ok: bool, detail: Any, **extra: Any) -> None:
    entry = {"name": name, "ok": bool(ok), "detail": detail, **extra}
    RESULTS.append(entry)
    flag = "PASS" if ok else "FAIL"
    print(f"[{flag}] {name}: {detail}")


def ema(values: List[float], period: int) -> List[Optional[float]]:
    if period <= 0:
        raise ValueError("EMA period must be > 0")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def last_crossover(
    fast: List[Optional[float]], slow: List[Optional[float]]
) -> Tuple[str, Dict[str, Any]]:
    meta: Dict[str, Any] = {}
    pairs = [
        (i, fast[i], slow[i])
        for i in range(len(fast))
        if fast[i] is not None and slow[i] is not None
    ]
    if len(pairs) < 2:
        return "HOLD", {"reason": "insufficient_ema_history"}
    i1, f1, s1 = pairs[-2]
    i2, f2, s2 = pairs[-1]
    meta.update(
        {
            "prev_index": i1,
            "index": i2,
            "ema_fast_prev": f1,
            "ema_slow_prev": s1,
            "ema_fast": f2,
            "ema_slow": s2,
        }
    )
    if f1 <= s1 and f2 > s2:
        return "BUY", meta
    if f1 >= s1 and f2 < s2:
        return "SELL", meta
    if f2 > s2:
        meta["bias"] = "bullish"
    elif f2 < s2:
        meta["bias"] = "bearish"
    else:
        meta["bias"] = "neutral"
    return "HOLD", meta


def summarize_instruments(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    summary = []
    for row in rows:
        quote = row.get("quote") or {}
        trade = row.get("trade") or {}
        bid0 = ((quote.get("bid") or [{}])[0] or {}).get("price")
        ask0 = ((quote.get("offer") or quote.get("ask") or [{}])[0] or {}).get("price")
        summary.append(
            {
                "contract_symbol": row.get("contract_symbol") or row.get("symbol"),
                "symbol_type": row.get("symbolType") or row.get("trading_symbol"),
                "name": row.get("name"),
                "match_price": trade.get("matchPrice"),
                "bid": bid0,
                "ask": ask0,
                "volume": trade.get("totalVolumeTraded"),
            }
        )
    return summary


def main() -> int:
    # Soft affordability so we can still hit the live API once and capture rejection.
    trader = DerivativeTrading(
        default_symbol=SYMBOL_TYPE,
        risk=OrderRiskConfig(
            default_quantity=QTY,
            max_quantity=max(QTY, 1),
            require_affordable=False,
            allow_qmax_warning=True,
        ),
    )
    client = trader.client
    skip_live = os.getenv("SKIP_LIVE_ORDER", "").strip().lower() in {"1", "true", "yes"}
    force_order = os.getenv("FORCE_DERIV_ORDER", "").strip().lower() in {"1", "true", "yes"}

    report: Dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "symbol_type": SYMBOL_TYPE,
        "strategy": {"ema_fast": EMA_FAST, "ema_slow": EMA_SLOW, "resolution": OHLC_RESOLUTION},
        "token_flow": "send_email_otp → IMAP → create_trading_token",
        "tp_sl_schema": "nested takeProfit/stopLoss OpenAPI (DELTA_PRICE)",
        "steps": RESULTS,
    }

    print("\n=== 1) DERIVATIVE INSTRUMENTS ===\n")
    try:
        instruments = client.list_derivative_instruments(enrich_quotes=True)
        summary = summarize_instruments(instruments)
        report["instruments"] = summary
        log(
            "list_derivative_instruments",
            len(summary) > 0,
            f"n={len(summary)}",
            symbols=[s["symbol_type"] for s in summary],
        )
        for s in summary:
            print(
                f"  {s['symbol_type']:8} {s['contract_symbol']}  "
                f"match={s['match_price']} bid={s['bid']} ask={s['ask']} vol={s['volume']}"
            )
    except Exception as exc:
        log("list_derivative_instruments", False, str(exc))
        _write(report)
        return 1

    resolved = trader.resolve(SYMBOL_TYPE)
    report["resolved"] = resolved.to_dict()
    log("resolve_symbol", True, report["resolved"])
    contract = resolved.contract
    trading = resolved.trading

    print("\n=== 2) OHLC + EMA SIGNAL ===\n")
    ohlc = trader.get_ohlc(
        SYMBOL_TYPE,
        resolution=OHLC_RESOLUTION,
        lookback_days=OHLC_LOOKBACK_DAYS,
    )
    closes = [float(x) for x in (ohlc.get("c") or [])]
    times = list(ohlc.get("t") or [])
    log("get_ohlc", len(closes) >= EMA_SLOW, f"bars={len(closes)}")
    report["ohlc_bars"] = len(closes)
    report["ohlc_last_close"] = closes[-1] if closes else None

    signal = "HOLD"
    signal_meta: Dict[str, Any] = {}
    if len(closes) >= EMA_SLOW:
        fast_s = ema(closes, EMA_FAST)
        slow_s = ema(closes, EMA_SLOW)
        signal, signal_meta = last_crossover(fast_s, slow_s)
        signal_meta["last_close"] = closes[-1]
        signal_meta["last_ts"] = times[-1] if times else None

    try:
        snap = trader.snapshot(SYMBOL_TYPE)
        ctx = StrategyContext(
            symbol=SYMBOL_TYPE,
            contract=contract,
            trading=trading,
            resolution=OHLC_RESOLUTION,
            ohlc=ohlc,
            last_price=snap.get("last_price") or (closes[-1] if closes else None),
            quote=snap.get("quote"),
            trade=snap.get("trade"),
            positions=snap.get("positions") or [],
            orders=snap.get("orders") or [],
            balances=snap.get("balances"),
            session=snap.get("session"),
            bar_index=len(closes) - 1,
            bar_time=int(times[-1]) if times else None,
        )
        reg_sig = create_strategy("ema", {"fast": EMA_FAST, "slow": EMA_SLOW}).evaluate(ctx)
        signal_meta["registry_ema"] = reg_sig.to_dict()
        log("registry_ema_signal", True, reg_sig.action, reason=reg_sig.reason)
    except Exception as exc:
        log("registry_ema_signal", False, str(exc))

    report["signal"] = signal
    report["signal_meta"] = signal_meta
    log("ema_signal", True, f"{signal}", meta=signal_meta)

    side = "NB"
    if signal == "BUY":
        side = "NB"
    elif signal == "SELL":
        side = "NS"
    elif signal_meta.get("bias") == "bearish":
        side = "NS"
    report["order_side"] = side

    print("\n=== 3) ACCOUNT / LIMITS / PPSE ===\n")
    bal = trader.get_balances()
    remain = int(bal.get("remain_secure") or 0)
    log("get_balances_derivative", True, f"remainSecure={remain}", body=bal.get("derivative"))
    report["balances_derivative"] = bal.get("derivative")

    limits = trader.get_limits(SYMBOL_TYPE)
    report["limits"] = limits.to_dict()
    log("get_derivative_order_limits", limits.is_tradable, limits.to_dict())

    initial_rate = None
    lp = None
    try:
        st, loans = client.get_loan_packages(
            trader.account_no, "DERIVATIVE", symbol=trading
        )
        pkgs = (loans or {}).get("loanPackages") or []
        if pkgs:
            lp = int(pkgs[0]["id"])
            initial_rate = pkgs[0].get("initialRate")
        log("get_loan_packages", st == 200 and bool(pkgs), f"HTTP {st} n={len(pkgs)} id={lp}")
    except Exception as exc:
        log("get_loan_packages", False, str(exc))
        lp = trader.get_loan_package_id(SYMBOL_TYPE)

    last = closes[-1] if closes else float(limits.basic_price or 0)
    order_price = trader.passive_order_price(side, SYMBOL_TYPE)
    report["intended_order_price"] = order_price

    entry_for_demo = float(last or 0)
    if side == "NB":
        demo_sl, demo_tp = entry_for_demo - DEMO_SL_POINTS, entry_for_demo + DEMO_TP_POINTS
    else:
        demo_sl, demo_tp = entry_for_demo + DEMO_SL_POINTS, entry_for_demo - DEMO_TP_POINTS
    nested_body = DNSEClientV2.build_pnl_config_body(
        entry_price=entry_for_demo,
        side=side,
        stop_loss=demo_sl,
        take_profit=demo_tp,
        take_profit_enabled=True,
        stop_loss_enabled=True,
        trailing_enabled=False,
    )
    report["nested_pnl_config_preview"] = nested_body
    log(
        "build_pnl_config_body",
        "takeProfit" in nested_body and "stopLoss" in nested_body,
        nested_body,
    )

    ppse = trader.get_ppse(SYMBOL_TYPE, price=last, loan_package_id=lp)
    qmax_buy = int(ppse.get("qmax_buy") or 0)
    qmax_sell = int(ppse.get("qmax_sell") or 0)
    qmax = qmax_buy if side == "NB" else qmax_sell
    log("get_ppse", True, f"qmaxBuy={qmax_buy} qmaxSell={qmax_sell} price={last}", body=ppse)
    report["ppse"] = ppse

    pos_before = trader.get_positions(raise_on_error=False)
    log("get_positions_before", True, f"n={len(pos_before)}", body=pos_before)
    report["positions_before"] = pos_before

    est_margin = None
    if last and initial_rate is not None:
        try:
            est_margin = float(last) * 100_000.0 * float(initial_rate)
        except Exception:
            est_margin = None
    can_afford = qmax >= QTY
    report["affordability"] = {
        "remain_secure": remain,
        "qmax": qmax,
        "est_initial_margin_1lot": est_margin,
        "can_afford": can_afford,
    }
    log(
        "affordability",
        can_afford,
        f"qmax={qmax} remainSecure={remain} est_margin≈{est_margin}",
    )

    if skip_live:
        log("skip_live_order", True, "SKIP_LIVE_ORDER=1 — no OTP / no place")
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(report)
        _print_summary(report)
        return 0

    if not can_afford and not force_order:
        log(
            "margin_gate",
            False,
            f"qmax={qmax} < qty={QTY}; remainSecure={remain}. "
            f"Will attempt place once to capture API error "
            f"(set FORCE_DERIV_ORDER=1 to suppress this note). "
            f"Typical 1-lot margin ≈ {est_margin or '35–40M'} VND.",
        )

    print("\n=== 4) TRADING TOKEN (email OTP) ===\n")
    try:
        token = trader.ensure_trading_token()
        log("ensure_trading_token", bool(token), "email OTP → trading token OK")
        report["token_obtained"] = True
    except Exception as exc:
        log("ensure_trading_token", False, str(exc))
        report["token_obtained"] = False
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(report)
        _print_summary(report)
        return 1

    print("\n=== 5) PLACE / MODIFY / CANCEL ===\n")
    report["can_afford"] = can_afford
    order_id = None
    try:
        placed = trader.place(
            side,
            order_price,
            QTY,
            symbol=SYMBOL_TYPE,
            obtain_token=False,
        )
        order_id = placed.get("order_id")
        report["place"] = {
            "status": placed.get("status"),
            "body": placed.get("body"),
            "warnings": placed.get("warnings"),
        }
        log(
            "place_derivative_order",
            (placed.get("status") or 0) < 400,
            f"order_id={order_id}",
            body=placed.get("body"),
        )
    except (DNSEAPIError, OrderValidationError, ValueError) as exc:
        body = getattr(exc, "body", None)
        code = getattr(exc, "code", None)
        report["place"] = {"error": str(exc), "code": code, "body": body}
        log("place_derivative_order", False, f"{exc}", code=code, body=body)

    if order_id:
        time.sleep(0.8)
        try:
            detail = trader.get_order(order_id)
            log("get_order_detail", True, detail)
            report["order_detail"] = detail
        except Exception as exc:
            detail = None
            log("get_order_detail", False, str(exc))

        order_status = (detail or {}).get("orderStatus") if isinstance(detail, dict) else None
        reject_error = (detail or {}).get("error") if isinstance(detail, dict) else None

        if order_status == "Rejected":
            log(
                "order_rejected_expected",
                reject_error in {"PURCHASING_POWER_NOT_ENOUGH", "QMAX_EXCEED"} or remain < 5_000_000,
                f"status={order_status} error={reject_error}",
            )
            report["modify"] = {"skipped": True, "reason": f"orderStatus={order_status}"}
            report["cancel"] = {"skipped": True, "reason": f"orderStatus={order_status}"}
        else:
            try:
                mod_price = (
                    round(float(order_price) + float(limits.tick_size), 1)
                    if side == "NB"
                    else round(float(order_price) - float(limits.tick_size), 1)
                )
                mod = trader.modify(order_id, price=mod_price, quantity=QTY, symbol=SYMBOL_TYPE)
                log("modify_derivative_order", True, f"price={mod_price}", body=mod)
                report["modify"] = {"body": mod, "price": mod_price}
            except Exception as exc:
                log("modify_derivative_order", False, str(exc))
                report["modify"] = {"error": str(exc)}

            try:
                cancelled = trader.cancel(order_id)
                log("cancel_derivative_order", True, cancelled)
                report["cancel"] = cancelled
            except Exception as exc:
                log("cancel_derivative_order", False, str(exc))
                report["cancel"] = {"error": str(exc)}

    print("\n=== 6) POSITIONS / EXCHANGE TP-SL / CLOSE ===\n")
    pos2 = trader.get_positions(raise_on_error=False)
    log("get_positions_after", True, f"n={len(pos2)}", body=pos2)
    report["positions_after"] = pos2
    for p in pos2:
        pid = p.get("id")
        if not pid:
            continue
        avg = float(p.get("averagePrice") or p.get("costPrice") or last or 0)
        p_side = str(p.get("side") or p.get("positionSide") or side).upper()
        if p_side in {"LONG", "BUY"}:
            p_side = "NB"
        elif p_side in {"SHORT", "SELL"}:
            p_side = "NS"
        if p_side == "NB":
            sl_px, tp_px = avg - DEMO_SL_POINTS, avg + DEMO_TP_POINTS
        else:
            sl_px, tp_px = avg + DEMO_SL_POINTS, avg - DEMO_TP_POINTS
        try:
            tpsl = trader.set_tp_sl_position(
                pid,
                stop_loss=sl_px,
                take_profit=tp_px,
                entry_price=avg,
                side=p_side,
                obtain_token=False,
                verify=True,
            )
            log(
                "set_tp_sl_position",
                bool(tpsl.get("verified", True)),
                f"id={pid} avg={avg} sl={sl_px} tp={tp_px}",
                body=tpsl,
            )
            report.setdefault("exchange_tp_sl", []).append(tpsl)
        except Exception as exc:
            log("set_tp_sl_position", False, str(exc))
            report.setdefault("exchange_tp_sl", []).append({"id": pid, "error": str(exc)})
        try:
            closed = trader.close_position(pid)
            log("close_position", True, f"id={pid}", body=closed)
            report.setdefault("closes", []).append({"id": pid, "body": closed})
        except Exception as exc:
            log("close_position", False, str(exc))

    orders = trader.get_orders(raise_on_error=False)
    report["orders_after"] = orders
    log("get_orders_after", True, f"n={len(orders)}")

    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(report)
    _print_summary(report)

    critical = [
        r
        for r in RESULTS
        if not r["ok"]
        and r["name"]
        in {
            "list_derivative_instruments",
            "get_ohlc",
            "ensure_trading_token",
            "get_balances_derivative",
            "build_pnl_config_body",
        }
    ]
    return 1 if critical else 0


def _write(report: Dict[str, Any]) -> None:
    OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nWrote {OUT_PATH}")


def _print_summary(report: Dict[str, Any]) -> None:
    print("\n========== SUMMARY ==========")
    print(f"Instruments : {len(report.get('instruments') or [])}")
    print(f"Symbol      : {report.get('resolved')}")
    print(f"Signal      : {report.get('signal')} side={report.get('order_side')}")
    print(f"Afford      : {report.get('affordability')}")
    print(f"Nested TP/SL preview: {report.get('nested_pnl_config_preview')}")
    place = report.get("place")
    if place:
        print(f"Place       : {place}")
    if report.get("exchange_tp_sl"):
        print(f"Exchange TP/SL: {report.get('exchange_tp_sl')}")
    print(f"Passed steps: {sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)}")
    print("=============================\n")


if __name__ == "__main__":
    raise SystemExit(main())
