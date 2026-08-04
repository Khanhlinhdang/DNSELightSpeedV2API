#!/usr/bin/env python3
"""
Fetch max M5 OHLC for VN30F1M, run O(n) SMC signal frequency + SL/TP backtest,
and verify related API features (incl. pnl-configs).

Writes: smc_m5_long_backtest_results.json
"""
from __future__ import annotations

import json
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.backtest import run_backtest
from dnse_auto_bot.engine.position_risk import PositionRiskConfig, PositionRiskEngine
from dnse_auto_bot.engine.registry import create as create_strategy
from dnse_auto_bot.sdk.client import DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading
from dnse_auto_bot.strategies.smc_lq_ob import (
    DEFAULT_SMC_PARAMS,
    build_smc_frame,
    simulate_lq_ob_entries,
)

OUT = Path(__file__).resolve().parent / "smc_m5_long_backtest_results.json"
CACHE = Path(__file__).resolve().parent / "vn30f1m_m5_ohlc_cache.json"


def _merge_ohlc(chunks: List[Dict[str, List[Any]]]) -> Dict[str, List[Any]]:
    by_t: Dict[int, Dict[str, Any]] = {}
    for ohlc in chunks:
        ts = list(ohlc.get("t") or [])
        for i, t in enumerate(ts):
            ti = int(t)
            by_t[ti] = {
                "t": ti,
                "o": float((ohlc.get("o") or [None])[i]),
                "h": float((ohlc.get("h") or [None])[i]),
                "l": float((ohlc.get("l") or [None])[i]),
                "c": float((ohlc.get("c") or [None])[i]),
                "v": float((ohlc.get("v") or [0])[i] if i < len(ohlc.get("v") or []) else 0),
            }
    keys = sorted(by_t)
    return {
        "t": keys,
        "o": [by_t[k]["o"] for k in keys],
        "h": [by_t[k]["h"] for k in keys],
        "l": [by_t[k]["l"] for k in keys],
        "c": [by_t[k]["c"] for k in keys],
        "v": [by_t[k]["v"] for k in keys],
    }


def fetch_max_m5(trader: DerivativeTrading, symbol: str = "VN30F1M") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    meta: Dict[str, Any] = {"windows": [], "symbol": symbol, "resolution": "5"}
    chunks: List[Dict[str, List[Any]]] = []
    to_ts = int(time.time())
    window_days = [30, 90, 180, 365, 365, 365, 365]
    seen_min: Optional[int] = None
    for days in window_days:
        from_ts = to_ts - days * 86400
        print(f"fetch OHLC window days={days} from={from_ts} to={to_ts}", flush=True)
        ohlc = trader.get_ohlc(symbol, resolution="5", from_ts=from_ts, to_ts=to_ts)
        n = len(ohlc.get("t") or [])
        meta["windows"].append({"from": from_ts, "to": to_ts, "n": n, "days": days})
        if n == 0:
            break
        chunks.append(ohlc)
        times = [int(x) for x in ohlc["t"]]
        oldest = min(times)
        if seen_min is not None and oldest >= seen_min:
            break
        seen_min = oldest if seen_min is None else min(seen_min, oldest)
        to_ts = oldest - 1
        if n < 50:
            break
    merged = _merge_ohlc(chunks) if chunks else {"t": [], "o": [], "h": [], "l": [], "c": [], "v": []}
    meta["n_bars"] = len(merged.get("t") or [])
    if merged.get("t"):
        meta["from_iso"] = datetime.fromtimestamp(merged["t"][0], tz=timezone.utc).isoformat()
        meta["to_iso"] = datetime.fromtimestamp(merged["t"][-1], tz=timezone.utc).isoformat()
        meta["span_days"] = round((merged["t"][-1] - merged["t"][0]) / 86400, 2)
    return merged, meta


def ohlc_to_df(ohlc: Dict[str, List[Any]]) -> pd.DataFrame:
    n = len(ohlc.get("c") or [])
    return pd.DataFrame(
        {
            "index": np.arange(n, dtype=float),
            "open": [float(x) for x in (ohlc.get("o") or [])[:n]],
            "high": [float(x) for x in (ohlc.get("h") or [])[:n]],
            "low": [float(x) for x in (ohlc.get("l") or [])[:n]],
            "close": [float(x) for x in (ohlc.get("c") or [])[:n]],
            "volume": [float(x) for x in (ohlc.get("v") or [0] * n)[:n]],
            "time": list(ohlc.get("t") or [0] * n)[:n],
        }
    )


def replay_entries(
    ohlc: Dict[str, List[Any]],
    entries: List[Dict[str, Any]],
    *,
    fee_points: float = 0.5,
    max_hold_bars: int = 288,
) -> Dict[str, Any]:
    """One-position-at-a-time replay using entry SL/TP against subsequent bars."""
    high = [float(x) for x in (ohlc.get("h") or [])]
    low = [float(x) for x in (ohlc.get("l") or [])]
    close = [float(x) for x in (ohlc.get("c") or [])]
    times = list(ohlc.get("t") or [])
    trades: List[Dict[str, Any]] = []
    busy_until = -1
    equity = 0.0
    curve = [0.0]
    pnls: List[float] = []

    for e in entries:
        bar = int(e["bar"])
        if bar <= busy_until or bar >= len(close):
            continue
        side = e["side"]
        entry = float(e["price"])
        sl = float(e["sl"])
        tp = float(e["tp"])
        exit_px = None
        exit_bar = None
        reason = "eod"
        end = min(len(close) - 1, bar + max_hold_bars)
        for j in range(bar + 1, end + 1):
            if side == "BUY":
                if low[j] <= sl:
                    exit_px, exit_bar, reason = sl, j, "stop_loss"
                    break
                if high[j] >= tp:
                    exit_px, exit_bar, reason = tp, j, "take_profit"
                    break
            else:
                if high[j] >= sl:
                    exit_px, exit_bar, reason = sl, j, "stop_loss"
                    break
                if low[j] <= tp:
                    exit_px, exit_bar, reason = tp, j, "take_profit"
                    break
        if exit_px is None:
            exit_bar = end
            exit_px = close[exit_bar]
            reason = "time_stop"
        sign = 1 if side == "BUY" else -1
        pnl = (exit_px - entry) * sign - fee_points
        equity += pnl
        pnls.append(pnl)
        busy_until = exit_bar
        curve.append(equity)
        trades.append(
            {
                "side": side,
                "tag": e.get("tag"),
                "entry_bar": bar,
                "exit_bar": exit_bar,
                "entry_time": times[bar] if bar < len(times) else None,
                "exit_time": times[exit_bar] if exit_bar < len(times) else None,
                "entry": entry,
                "exit": exit_px,
                "sl": sl,
                "tp": tp,
                "pnl_points": round(pnl, 2),
                "reason": reason,
            }
        )

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    peak = 0.0
    max_dd = 0.0
    for e in curve:
        peak = max(peak, e)
        if peak:
            max_dd = max(max_dd, (peak - e) / abs(peak) if peak else 0.0)
    return {
        "n_trades": len(trades),
        "realized_pnl_points": round(equity, 2),
        "winrate": (len(wins) / len(pnls)) if pnls else 0.0,
        "profit_factor": (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (999.0 if wins else 0.0),
        "max_drawdown": max_dd,
        "trades_sample": trades[:40],
        "exit_reasons": {
            k: sum(1 for t in trades if t["reason"] == k)
            for k in ("stop_loss", "take_profit", "time_stop", "eod")
        },
    }


def feature_checks(client: DNSEClientV2, trader: DerivativeTrading) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    st, _ = client.get_balances()
    out["balances"] = {"status": st, "ok": st == 200}
    st, _ = client.get_trading_session(tsc_prod_grp_id="FIO")
    out["session"] = {"status": st, "ok": st < 400}
    body = DNSEClientV2.build_pnl_config_body(
        entry_price=1900, side="NB", stop_loss=1890, take_profit=1920
    )
    out["pnl_body_builder"] = {
        "ok": (
            isinstance(body.get("takeProfit"), dict)
            and body["takeProfit"].get("deltaPrice") == 20
            and body["stopLoss"].get("deltaPrice") == 10
        ),
        "body": body,
    }
    gst, gbody = client.get_pnl_configs_position(1, market_type="DERIVATIVE")
    out["get_pnl_configs"] = {
        "status": gst,
        "ok": gst in {200, 404},
        "code": (gbody or {}).get("code") if isinstance(gbody, dict) else None,
    }
    snap = trader.snapshot("VN30F1M")
    out["snapshot"] = {
        "ok": bool(snap.get("last_price") is not None or snap.get("resolved")),
        "last_price": snap.get("last_price"),
        "n_orders": len(snap.get("orders") or []),
        "n_positions": len(snap.get("positions") or []),
    }
    return out


def main() -> int:
    t0 = time.time()
    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    trader = DerivativeTrading(client=client, default_symbol="VN30F1M")
    resolved = trader.resolve("VN30F1M")

    if CACHE.exists() and "--refresh" not in sys.argv:
        cached = json.loads(CACHE.read_text(encoding="utf-8"))
        ohlc, meta = cached.get("ohlc") or {}, cached.get("meta") or {}
        print(f"loaded cache bars={meta.get('n_bars')}", flush=True)
    else:
        ohlc, meta = fetch_max_m5(trader, "VN30F1M")
        CACHE.write_text(json.dumps({"meta": meta, "ohlc": ohlc}, ensure_ascii=False), encoding="utf-8")
        print(f"cached bars={meta.get('n_bars')} span_days={meta.get('span_days')}", flush=True)

    params = {**DEFAULT_SMC_PARAMS, "min_bars": 100, "risk_reward_ratio": 2.0}
    print("chunked SMC scan...", flush=True)
    df = ohlc_to_df(ohlc)
    chunk = 3000
    overlap = 500
    all_entries: List[Dict[str, Any]] = []
    seen_keys = set()
    t1 = time.time()
    start = 0
    while start < len(df):
        end = min(len(df), start + chunk)
        part = df.iloc[start:end].reset_index(drop=True)
        frame = build_smc_frame(part, params)
        local = simulate_lq_ob_entries(frame, params)
        # Drop entries in overlap warm-up except first chunk
        warm = 0 if start == 0 else overlap
        for e in local:
            bar_local = int(e["bar"])
            if bar_local < warm:
                continue
            gbar = start + bar_local
            key = (gbar, e["side"], e.get("tag"), round(float(e["price"]), 1))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ee = dict(e)
            ee["bar"] = gbar
            all_entries.append(ee)
        print(f"  chunk {start}:{end} local_entries={len(local)} total={len(all_entries)}", flush=True)
        if end >= len(df):
            break
        start = end - overlap
    entries = all_entries
    print(f"scan done in {time.time()-t1:.1f}s entries={len(entries)}", flush=True)
    n = max(len(df), 1)
    longs = sum(1 for e in entries if e["side"] == "BUY")
    shorts = sum(1 for e in entries if e["side"] == "SELL")
    signal_frequency = {
        "n_bars": n,
        "n_entries": len(entries),
        "longs": longs,
        "shorts": shorts,
        "entry_per_1000_bars": round(1000.0 * len(entries) / n, 3),
        "entries_per_day": round(len(entries) / max(float(meta.get("span_days") or 1), 1e-9), 3),
        "chunk": chunk,
        "overlap": overlap,
        "entries_sample": entries[:30],
    }
    print(
        f"entries={len(entries)} ({longs}L/{shorts}S) per1000={signal_frequency['entry_per_1000_bars']}",
        flush=True,
    )

    print("replay SL/TP...", flush=True)
    bt_fast = replay_entries(ohlc, entries, fee_points=0.5, max_hold_bars=288)

    # Engine path smoke on last 2500 bars (truncated context makes evaluate feasible)
    tail = 2500
    ohlc_tail = {k: (v[-tail:] if isinstance(v, list) else v) for k, v in ohlc.items()}
    print(f"engine run_backtest last {len(ohlc_tail.get('c') or [])} bars...", flush=True)
    strategy_bt = create_strategy("smc_lq_ob", dict(params))
    risk = PositionRiskEngine(
        PositionRiskConfig(max_loss_per_trade_points=12, max_hold_seconds=14400)
    )
    bt_engine = run_backtest(
        strategy_bt,
        symbol="VN30F1M",
        contract=resolved.contract,
        ohlc=ohlc_tail,
        quantity=1,
        resolution="5",
        closed_bar_only=True,
        fee_points=0.5,
        position_risk=risk,
        min_bars=100,
    )

    print("feature checks...", flush=True)
    features = feature_checks(client, trader)
    report = {
        "elapsed_sec": round(time.time() - t0, 2),
        "ohlc_meta": meta,
        "signal_frequency": signal_frequency,
        "fast_backtest": bt_fast,
        "engine_backtest_tail": {
            "bars": bt_engine.bars,
            "signals": bt_engine.signals,
            "fills": bt_engine.fills,
            "realized_pnl_points": bt_engine.realized_pnl_points,
            "winrate": bt_engine.winrate,
            "profit_factor": bt_engine.profit_factor,
            "max_drawdown": bt_engine.max_drawdown,
            "n_entry_signals": len(bt_engine.entry_signals),
            "reason_counts_top": dict(list((bt_engine.reason_counts or {}).items())[:12]),
        },
        "features": features,
        "exchange_tp_sl_note": (
            "Live set_tp_sl_position wired; hard SL/TP deferred to exchange when "
            "use_exchange_tp_sl=true (bot keeps trailing/time-stop only)."
        ),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "elapsed_sec",
                    "ohlc_meta",
                    "signal_frequency",
                    "fast_backtest",
                    "engine_backtest_tail",
                    "features",
                )
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )
    print("WROTE", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
