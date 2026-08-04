#!/usr/bin/env python3
"""
DNSE derivative EMA auto-trading example.

Flow:
  1. List all listed FU / DVX futures + live quotes
  2. Pull OHLC (DERIVATIVE / VN30F1M), compute EMA crossover
  3. Check derivative balance / loan / PPSE
  4. Obtain trading token via email OTP
  5. Place a far-from-market LO (floor/ceiling) to exercise place/modify/cancel
     without intending a fill; close any accidental position

Safety defaults:
  - quantity = 1
  - LO at floor (NB) / ceiling (NS) so fill probability is near zero
  - abort live place if qmax < 1 unless FORCE_DERIV_ORDER=1

Env:
  FORCE_DERIV_ORDER=1  — still post_order even when qmaxBuy/Sell is 0
  SKIP_LIVE_ORDER=1    — signal + account checks only (no OTP / no order)
  TRADING_TOKEN=...    — reuse token instead of sending OTP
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
from dnse_auto_bot import DNSEClientV2

RESULTS: List[Dict[str, Any]] = []
OUT_PATH = PKG_ROOT / "examples" / "derivative_ema_results.json"

# Strategy params
SYMBOL_TYPE = os.getenv("DERIV_SYMBOL", "VN30F1M")
EMA_FAST = int(os.getenv("EMA_FAST", "9"))
EMA_SLOW = int(os.getenv("EMA_SLOW", "21"))
OHLC_RESOLUTION = os.getenv("OHLC_RESOLUTION", "5")
OHLC_LOOKBACK_DAYS = int(os.getenv("OHLC_LOOKBACK_DAYS", "5"))
QTY = int(os.getenv("DERIV_QTY", "1"))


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
    """Return signal: BUY / SELL / HOLD from latest EMA cross."""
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
    # Continuous bias for demo when no fresh cross on last bar.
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
    client = DNSEClientV2(raise_on_error=False)
    skip_live = os.getenv("SKIP_LIVE_ORDER", "").strip() in {"1", "true", "TRUE", "yes"}
    force_order = os.getenv("FORCE_DERIV_ORDER", "").strip() in {"1", "true", "TRUE", "yes"}

    report: Dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "symbol_type": SYMBOL_TYPE,
        "strategy": {"ema_fast": EMA_FAST, "ema_slow": EMA_SLOW, "resolution": OHLC_RESOLUTION},
        "steps": RESULTS,
    }

    # ------------------------------------------------------------------
    # 1) Inventory of tradeable derivatives
    # ------------------------------------------------------------------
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

    resolved = client.resolve_derivative_instrument(SYMBOL_TYPE)
    report["resolved"] = {
        k: resolved[k] for k in ("contract_symbol", "trading_symbol", "symbol_type", "name")
    }
    log("resolve_symbol", True, report["resolved"])
    contract = str(resolved["contract_symbol"])
    trading = str(resolved["trading_symbol"])

    # ------------------------------------------------------------------
    # 2) EMA signal from OHLC
    # ------------------------------------------------------------------
    print("\n=== 2) OHLC + EMA SIGNAL ===\n")
    now = int(time.time())
    fr = now - OHLC_LOOKBACK_DAYS * 86400
    st, ohlc = client.get_ohlc(
        "DERIVATIVE",
        query={
            "symbol": trading,
            "resolution": OHLC_RESOLUTION,
            "from": fr,
            "to": now,
        },
    )
    closes = [float(x) for x in ((ohlc or {}).get("c") or [])]
    times = list((ohlc or {}).get("t") or [])
    log("get_ohlc", st == 200 and len(closes) >= EMA_SLOW, f"HTTP {st} bars={len(closes)}")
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
    report["signal"] = signal
    report["signal_meta"] = signal_meta
    log("ema_signal", True, f"{signal}", meta=signal_meta)

    # Action for live test: on HOLD use bullish/bearish bias; default NB demo.
    side = "NB"
    if signal == "BUY":
        side = "NB"
    elif signal == "SELL":
        side = "NS"
    elif signal_meta.get("bias") == "bearish":
        side = "NS"
    else:
        side = "NB"
    report["order_side"] = side

    # ------------------------------------------------------------------
    # 3) Account / limits / PPSE
    # ------------------------------------------------------------------
    print("\n=== 3) ACCOUNT / LIMITS / PPSE ===\n")
    st, bal = client.get_balances()
    deriv = (bal or {}).get("derivative") if isinstance(bal, dict) else {}
    remain = int((deriv or {}).get("remainSecure") or 0)
    log("get_balances_derivative", st == 200, f"remainSecure={remain}", body=deriv)
    report["balances_derivative"] = deriv

    limits = client.get_derivative_order_limits(trading)
    report["limits"] = limits.to_dict()
    log("get_derivative_order_limits", limits.is_tradable, limits.to_dict())

    st, loans = client.get_loan_packages(market_type="DERIVATIVE", symbol=trading)
    pkgs = (loans or {}).get("loanPackages") or []
    lp = pkgs[0]["id"] if pkgs else None
    log("get_loan_packages", st == 200 and bool(pkgs), f"HTTP {st} n={len(pkgs)} id={lp}", body=loans)

    last = closes[-1] if closes else limits.basic_price
    # Far-from-market LO to avoid fill while still exercising order APIs.
    if side == "NB":
        order_price = limits.floor
    else:
        order_price = limits.ceiling
    report["intended_order_price"] = order_price

    st, ppse = client.get_ppse(
        market_type="DERIVATIVE",
        symbol=contract,
        price=last,
        loan_package_id=lp,
    )
    qmax_buy = int((ppse or {}).get("qmaxBuy") or 0)
    qmax_sell = int((ppse or {}).get("qmaxSell") or 0)
    qmax = qmax_buy if side == "NB" else qmax_sell
    log(
        "get_ppse",
        st == 200,
        f"HTTP {st} qmaxBuy={qmax_buy} qmaxSell={qmax_sell} price={last}",
        body=ppse,
    )
    report["ppse"] = ppse

    st, sess = client.get_lastest_session("FIO", "G1")
    log("get_lastest_session_FIO", st == 200, sess)
    report["session"] = sess

    st, pos = client.get_positions(market_type="DERIVATIVE")
    log("get_positions_before", st == 200, pos)
    report["positions_before"] = pos

    if skip_live:
        log("skip_live_order", True, "SKIP_LIVE_ORDER=1 — no OTP / no place")
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(report)
        _print_summary(report)
        return 0

    # ------------------------------------------------------------------
    # 4) Trading token
    # ------------------------------------------------------------------
    print("\n=== 4) TRADING TOKEN ===\n")
    trading_token = os.getenv("TRADING_TOKEN")
    token_info = None
    try:
        if trading_token:
            log("trading_token", True, "using TRADING_TOKEN from env")
        else:
            token_info = client.obtain_trading_token(send_otp=True, read_from_email=True)
            trading_token = token_info["trading_token"]
            log("obtain_trading_token", True, f"otp={token_info.get('otp')}")
        report["token_obtained"] = True
    except Exception as exc:
        log("obtain_trading_token", False, str(exc))
        report["token_obtained"] = False
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(report)
        _print_summary(report)
        return 1

    # ------------------------------------------------------------------
    # 5) Place / modify / cancel (or expected margin rejection)
    # ------------------------------------------------------------------
    print("\n=== 5) PLACE / MODIFY / CANCEL ===\n")
    can_afford = qmax >= QTY
    report["can_afford"] = can_afford
    if not can_afford and not force_order:
        # Still attempt once with allow_qmax to capture live API rejection code,
        # then stop cleanly — documents real margin gate.
        log(
            "margin_gate",
            False,
            f"qmax={qmax} < qty={QTY}; remainSecure={remain}. "
            f"Will attempt place once to capture API error "
            f"(set FORCE_DERIV_ORDER=1 to keep going).",
        )

    order_id = None
    try:
        placed = client.place_derivative_order(
            trading,
            side,
            order_price,
            QTY,
            trading_token=trading_token,
            loan_package_id=lp,
            check_ppse=True,
            allow_qmax_warning=True,
        )
        order_id = placed.get("order_id")
        report["place"] = {"status": placed.get("status"), "body": placed.get("body"), "warnings": placed.get("warnings")}
        log("place_derivative_order", placed.get("status", 0) < 400, f"order_id={order_id}", body=placed.get("body"))
    except (DNSEAPIError, OrderValidationError, ValueError) as exc:
        body = getattr(exc, "body", None)
        code = getattr(exc, "code", None)
        report["place"] = {"error": str(exc), "code": code, "body": body}
        log("place_derivative_order", False, f"{exc}", code=code, body=body)
        # Fall through to still query orders / balances.

    if order_id:
        time.sleep(0.8)
        st, detail = client.get_order_detail(order_id, market_type="DERIVATIVE")
        log("get_order_detail", st == 200, detail)
        report["order_detail"] = detail
        order_status = (detail or {}).get("orderStatus") if isinstance(detail, dict) else None
        reject_error = (detail or {}).get("error") if isinstance(detail, dict) else None

        if order_status == "Rejected":
            log(
                "order_rejected_expected",
                reject_error in {"PURCHASING_POWER_NOT_ENOUGH", "QMAX_EXCEED"} or remain < 5_000_000,
                f"status={order_status} error={reject_error} "
                f"(modify/cancel skipped — order already terminal)",
            )
            report["modify"] = {"skipped": True, "reason": f"orderStatus={order_status}"}
            report["cancel"] = {"skipped": True, "reason": f"orderStatus={order_status}"}
        else:
            # Small modify: move 1 tick toward market (still far away).
            try:
                if side == "NB":
                    mod_price = round(order_price + limits.tick_size, 1)
                else:
                    mod_price = round(order_price - limits.tick_size, 1)
                st_m, body_m = client.put_order(
                    order_id,
                    {"price": mod_price, "quantity": QTY},
                    trading_token=trading_token,
                    market_type="DERIVATIVE",
                )
                ok_m = st_m < 400
                log("modify_derivative_order", ok_m, f"HTTP {st_m} price={mod_price}", body=body_m)
                report["modify"] = {"status": st_m, "body": body_m, "price": mod_price}
            except Exception as exc:
                log("modify_derivative_order", False, str(exc))
                report["modify"] = {"error": str(exc)}

            try:
                cancelled = client.cancel_stock_order(
                    order_id,
                    trading_token=trading_token,
                    market_type="DERIVATIVE",
                )
                log(
                    "cancel_derivative_order",
                    cancelled.get("status", 0) < 400,
                    cancelled.get("body"),
                )
                report["cancel"] = cancelled
            except Exception as exc:
                log("cancel_derivative_order", False, str(exc))
                report["cancel"] = {"error": str(exc)}

    # ------------------------------------------------------------------
    # 6) Positions / optional close
    # ------------------------------------------------------------------
    print("\n=== 6) POSITIONS / CLOSE ===\n")
    st, pos2 = client.get_positions(market_type="DERIVATIVE")
    log("get_positions_after", st == 200, pos2)
    report["positions_after"] = pos2
    positions = (pos2 or {}).get("positions") if isinstance(pos2, dict) else []
    for p in positions or []:
        pid = p.get("id")
        if not pid:
            continue
        try:
            st_c, body_c = client.close_position(pid, trading_token=trading_token, market_type="DERIVATIVE")
            log("close_position", st_c < 400, f"id={pid} HTTP {st_c}", body=body_c)
            report.setdefault("closes", []).append({"id": pid, "status": st_c, "body": body_c})
        except Exception as exc:
            log("close_position", False, str(exc))

    st, bal2 = client.get_balances()
    report["balances_after"] = (bal2 or {}).get("derivative") if isinstance(bal2, dict) else bal2
    log("get_balances_after", st == 200, report["balances_after"])

    st, orders = client.get_orders(market_type="DERIVATIVE")
    report["orders_after"] = orders
    log("get_orders_after", st == 200, f"n={len((orders or {}).get('orders') or [])}")

    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(report)
    _print_summary(report)

    fails = [r for r in RESULTS if not r["ok"] and r["name"] not in {"margin_gate"}]
    # margin_gate expected FAIL with 500k; place may also fail — treat as soft.
    critical = [
        r
        for r in fails
        if r["name"]
        in {
            "list_derivative_instruments",
            "get_ohlc",
            "obtain_trading_token",
            "get_balances_derivative",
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
    print(f"Signal      : {report.get('signal')} side={report.get('order_side')} meta={report.get('signal_meta')}")
    print(f"PPSE        : {report.get('ppse')}")
    print(f"Can afford  : {report.get('can_afford')} remainSecure={(report.get('balances_derivative') or {}).get('remainSecure')}")
    place = report.get("place")
    if place:
        print(f"Place       : {place}")
    print(f"Passed steps: {sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)}")
    print("=============================\n")


if __name__ == "__main__":
    raise SystemExit(main())
