#!/usr/bin/env python3
"""
SMC LQ Sweep → Order-Block Retest strategy for dnse_auto_bot.

Ported signal model from atk-bot ``strategy.py`` / ``live_trade.py``
(Smart Money Concepts: Liquidity sweep → reverse OB retest → SL/TP by OB).

Dependencies: numpy, pandas, and local ``joshua`` helper (no ATK GUI).

Canonical package path: ``dnse_auto_bot.strategies.smc``.
Legacy import ``dnse_auto_bot.strategies.smc_lq_ob`` remains a compatibility shim.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from dnse_auto_bot.engine.registry import register
from dnse_auto_bot.strategy import (
    ACTION_BUY,
    ACTION_HOLD,
    ACTION_SELL,
    Strategy,
    StrategyContext,
    TradeSignal,
)

from . import joshua as smc_mod

_smc = smc_mod.smc

DEFAULT_SMC_PARAMS: Dict[str, Any] = {
    "swing_length": 5,
    "atr_period": 14,
    "ob_lookback_before_sweep": 40,
    "ob_retest_max_bars": 50,
    "continuation_atr_mult": 0.5,
    "min_ob_size_atr_mult": 0.35,
    "min_ob_percentage": 0.5,
    "sl_atr_mult": 0.25,
    "risk_reward_ratio": 2.0,
    "min_bars": 80,
}


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = pd.to_numeric(df["high"], errors="coerce")
    low = pd.to_numeric(df["low"], errors="coerce")
    close = pd.to_numeric(df["close"], errors="coerce")
    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / max(period, 1), adjust=False).mean()


def ohlc_context_to_frame(ctx: StrategyContext) -> pd.DataFrame:
    """Convert StrategyContext.ohlc (DNSE t/o/h/l/c/v) → pandas OHLCV."""
    ohlc = ctx.ohlc or {}
    n = len(ohlc.get("c") or [])
    if n == 0:
        return pd.DataFrame()
    vol = list(ohlc.get("v") or [0] * n)
    if len(vol) < n:
        vol = vol + [0] * (n - len(vol))
    return pd.DataFrame(
        {
            "index": np.arange(n, dtype=float),
            "open": [float(x) for x in (ohlc.get("o") or [])[:n]],
            "high": [float(x) for x in (ohlc.get("h") or [])[:n]],
            "low": [float(x) for x in (ohlc.get("l") or [])[:n]],
            "close": [float(x) for x in (ohlc.get("c") or [])[:n]],
            "volume": [float(x) for x in vol[:n]],
            "time": list(ohlc.get("t") or [0] * n)[:n],
        }
    )


def build_smc_frame(df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
    """
    Build indicator frame: Swing → OB + Liquidity + ATR.

    Mirrors atk-bot ``build_indicator_frame`` (signal path only; FVG/BOS optional off).
    """
    if df.empty:
        return df
    window = df.copy().reset_index(drop=True)
    swing_length = max(int(params.get("swing_length", 5) or 5), 1)
    if len(window) < swing_length * 2:
        swing_length = max(1, len(window) // 4)

    try:
        swing_data = _smc.swing_highs_lows(window, swing_length=swing_length).reset_index(drop=True)
    except Exception:
        swing_data = pd.DataFrame(
            {"SWHighLow": [np.nan] * len(window), "SWLevel": [np.nan] * len(window)}
        )

    try:
        ob = _smc.ob(window, swing_data).reset_index(drop=True)
    except Exception:
        ob = pd.DataFrame(
            {
                "OB": [np.nan] * len(window),
                "OBTop": [np.nan] * len(window),
                "OBBottom": [np.nan] * len(window),
                "OBVolume": [np.nan] * len(window),
                "OBMitigatedIndex": [np.nan] * len(window),
                "OBPercentage": [np.nan] * len(window),
            }
        )

    try:
        liq = _smc.liquidity(window, swing_data).reset_index(drop=True)
    except Exception:
        liq = pd.DataFrame(
            {
                "Liquidity": [np.nan] * len(window),
                "LQLevel": [np.nan] * len(window),
                "LQEnd": [np.nan] * len(window),
                "LQSwept": [np.nan] * len(window),
            }
        )

    frame = pd.concat(
        [window[["index", "open", "high", "low", "close", "volume"]], swing_data, ob, liq],
        axis=1,
    )
    frame["ATR"] = _atr(window, int(params.get("atr_period", 14) or 14))
    return frame


def simulate_lq_ob_entries(
    frame: pd.DataFrame,
    params: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Walk-forward LQ→OB engine; return every entry signal across the frame.

    Same algorithm as live ``simulate_lq_ob_last_entry``, but keeps all fills
    (used for long-history frequency / backtest without O(n²) recompute).
    """
    n = len(frame)
    if n < 5:
        return []

    p = {**DEFAULT_SMC_PARAMS, **(params or {})}
    close = pd.to_numeric(frame["close"], errors="coerce").fillna(0.0).to_numpy()
    open_ = pd.to_numeric(frame["open"], errors="coerce").fillna(0.0).to_numpy()
    high = pd.to_numeric(frame["high"], errors="coerce").fillna(0.0).to_numpy()
    low = pd.to_numeric(frame["low"], errors="coerce").fillna(0.0).to_numpy()
    atr_arr = pd.to_numeric(frame["ATR"], errors="coerce").fillna(0.0).to_numpy()

    liq = pd.to_numeric(frame.get("Liquidity"), errors="coerce").to_numpy()
    lq_level = pd.to_numeric(frame.get("LQLevel"), errors="coerce").to_numpy()
    lq_swept = pd.to_numeric(frame.get("LQSwept"), errors="coerce").to_numpy()
    ob_val = pd.to_numeric(frame.get("OB"), errors="coerce").to_numpy()
    ob_top = pd.to_numeric(frame.get("OBTop"), errors="coerce").to_numpy()
    ob_bottom = pd.to_numeric(frame.get("OBBottom"), errors="coerce").to_numpy()
    ob_mit = pd.to_numeric(frame.get("OBMitigatedIndex"), errors="coerce").to_numpy()
    ob_pct = pd.to_numeric(frame.get("OBPercentage"), errors="coerce").to_numpy()
    if ob_pct is None or len(ob_pct) != n:
        ob_pct = np.ones(n, dtype=float)

    upper_sweep_level = np.full(n, np.nan)
    lower_sweep_level = np.full(n, np.nan)
    for i in range(n):
        if np.isnan(liq[i]) or np.isnan(lq_swept[i]) or lq_swept[i] <= 0:
            continue
        j = int(lq_swept[i])
        if j < 0 or j >= n:
            continue
        level = float(lq_level[i]) if not np.isnan(lq_level[i]) else float(high[j] if liq[i] == 1 else low[j])
        if liq[i] == 1:
            upper_sweep_level[j] = level
        elif liq[i] == -1:
            lower_sweep_level[j] = level

    lookback = max(int(p.get("ob_lookback_before_sweep", 40) or 40), 1)
    retest_timeout = max(int(p.get("ob_retest_max_bars", 50) or 50), 1)
    cont_mult = max(float(p.get("continuation_atr_mult", 0.5) or 0.0), 0.0)
    min_size_mult = max(float(p.get("min_ob_size_atr_mult", 0.35) or 0.0), 0.0)
    min_pct = max(float(p.get("min_ob_percentage", 0.5) or 0.0), 0.0)
    sl_buffer_mult = float(p.get("sl_atr_mult", 0.25) or 0.0)
    rr_ratio = max(float(p.get("risk_reward_ratio", 2.0) or 2.0), 0.1)

    def _ob_credible(i: int, atr_ref: float) -> bool:
        if np.isnan(ob_val[i]) or ob_val[i] == 0:
            return False
        top_i, bot_i = ob_top[i], ob_bottom[i]
        if np.isnan(top_i) or np.isnan(bot_i):
            return False
        size = float(top_i - bot_i)
        if not np.isfinite(size) or size < atr_ref * min_size_mult:
            return False
        pct = 0.0 if np.isnan(ob_pct[i]) else float(ob_pct[i])
        return pct >= min_pct

    def _ob_unmitigated(i: int, upto_bar: int) -> bool:
        mit = ob_mit[i]
        return bool(np.isnan(mit) or mit == 0 or mit > upto_bar)

    def _find_entry_ob(direction: int, sweep_bar: int, sweep_level: float):
        atr_ref = float(atr_arr[sweep_bar]) if atr_arr[sweep_bar] > 0 else 1e-9
        lo = max(0, sweep_bar - lookback)
        for i in range(sweep_bar, lo - 1, -1):
            if not _ob_unmitigated(i, sweep_bar) or not _ob_credible(i, atr_ref):
                continue
            if direction < 0:
                if ob_val[i] != -1 or ob_bottom[i] > sweep_level:
                    continue
                return (i, float(ob_top[i]), float(ob_bottom[i]))
            if ob_val[i] != 1 or ob_top[i] < sweep_level:
                continue
            return (i, float(ob_top[i]), float(ob_bottom[i]))
        return None

    pending_dir = 0
    pending_top = np.nan
    pending_bottom = np.nan
    pending_start_bar = 0
    pending_sweep_level = np.nan
    pending_touched = False
    entries: List[Dict[str, Any]] = []

    def _clear_pending() -> None:
        nonlocal pending_dir, pending_touched
        pending_dir = 0
        pending_touched = False

    def _arm(direction: int, sweep_bar: int, sweep_level: float) -> None:
        nonlocal pending_dir, pending_top, pending_bottom, pending_start_bar
        nonlocal pending_sweep_level, pending_touched
        zone = _find_entry_ob(direction, sweep_bar, sweep_level)
        if zone is None:
            return
        _, top_v, bot_v = zone
        pending_top, pending_bottom = top_v, bot_v
        pending_dir = direction
        pending_start_bar = sweep_bar
        pending_sweep_level = sweep_level
        pending_touched = False

    for j in range(1, n):
        prev = j - 1
        if pending_dir != 0:
            atr_p = atr_arr[prev] if atr_arr[prev] > 0 else 0.0
            timed_out = (prev - pending_start_bar) > retest_timeout
            if pending_dir == -1:
                continued = (prev > pending_start_bar) and (
                    close[prev] >= (pending_sweep_level + cont_mult * atr_p)
                )
                action = "hold"
                if continued or timed_out:
                    _clear_pending()
                    action = "cancel"
                elif not pending_touched:
                    if low[prev] <= pending_top and high[prev] >= pending_bottom:
                        pending_touched = True
                        if close[prev] < pending_bottom:
                            action = "enter"
                else:
                    if close[prev] > pending_top:
                        _clear_pending()
                        action = "cancel"
                    elif close[prev] < pending_bottom:
                        action = "enter"
                if action == "enter":
                    price = float(open_[j])
                    sl = float(pending_top) + atr_arr[j] * sl_buffer_mult
                    risk = sl - price
                    if np.isfinite(risk) and risk > 0:
                        tp = price - risk * rr_ratio
                        entries.append(
                            {
                                "side": "SELL",
                                "price": round(price, 1),
                                "sl": round(sl, 1),
                                "tp": round(tp, 1),
                                "bar": j,
                                "tag": "SMC_LQ_Short",
                                "ob_top": float(pending_top),
                                "ob_bottom": float(pending_bottom),
                                "rr": rr_ratio,
                            }
                        )
                    _clear_pending()
            else:
                continued = (prev > pending_start_bar) and (
                    close[prev] <= (pending_sweep_level - cont_mult * atr_p)
                )
                action = "hold"
                if continued or timed_out:
                    _clear_pending()
                    action = "cancel"
                elif not pending_touched:
                    if high[prev] >= pending_bottom and low[prev] <= pending_top:
                        pending_touched = True
                        if close[prev] > pending_top:
                            action = "enter"
                else:
                    if close[prev] < pending_bottom:
                        _clear_pending()
                        action = "cancel"
                    elif close[prev] > pending_top:
                        action = "enter"
                if action == "enter":
                    price = float(open_[j])
                    sl = float(pending_bottom) - atr_arr[j] * sl_buffer_mult
                    risk = price - sl
                    if np.isfinite(risk) and risk > 0:
                        tp = price + risk * rr_ratio
                        entries.append(
                            {
                                "side": "BUY",
                                "price": round(price, 1),
                                "sl": round(sl, 1),
                                "tp": round(tp, 1),
                                "bar": j,
                                "tag": "SMC_LQ_Long",
                                "ob_top": float(pending_top),
                                "ob_bottom": float(pending_bottom),
                                "rr": rr_ratio,
                            }
                        )
                    _clear_pending()

        if pending_dir == 0:
            if not np.isnan(upper_sweep_level[prev]):
                _arm(-1, prev, float(upper_sweep_level[prev]))
            elif not np.isnan(lower_sweep_level[prev]):
                _arm(1, prev, float(lower_sweep_level[prev]))

    return entries


def simulate_lq_ob_last_entry(
    frame: pd.DataFrame,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Return newest-bar entry only (live / closed-bar semantics)."""
    entries = simulate_lq_ob_entries(frame, params)
    if not entries:
        return None
    last = entries[-1]
    if int(last["bar"]) == len(frame) - 1:
        return last
    return None


class SmcLqObStrategy(Strategy):
    """
    dnse_auto_bot Strategy adapter for SMC LQ→OB.

    ``evaluate(ctx)``:
      1. OHLC dict → DataFrame
      2. build_smc_frame (swing/OB/liquidity/ATR)
      3. simulate_lq_ob_last_entry
      4. Map to TradeSignal(+ SL/TP for PositionRiskEngine)
    """

    name = "smc_lq_ob"

    def __init__(self, **params: Any):
        self.params = {**DEFAULT_SMC_PARAMS, **params}
        self.last_debug: Dict[str, Any] = {}

    def evaluate(self, ctx: StrategyContext) -> TradeSignal:
        min_bars = int(self.params.get("min_bars", 80) or 80)
        df = ohlc_context_to_frame(ctx)
        self.last_debug = {
            "n_bars": len(df),
            "symbol": ctx.symbol,
            "bar_time": ctx.bar_time,
            "last_price": ctx.last_price,
        }
        if len(df) < min_bars:
            return TradeSignal.hold("smc_warmup", **self.last_debug)

        # If already in a position for this symbol, let PositionRiskEngine / flatten handle exits
        if ctx.positions:
            self.last_debug["has_position"] = True
            return TradeSignal.hold("smc_has_position", n_pos=len(ctx.positions))

        # Live path: only need recent lookback for speed (full history not required each poll).
        max_ctx = int(self.params.get("max_context_bars", 1500) or 1500)
        if len(df) > max_ctx:
            df = df.iloc[-max_ctx:].reset_index(drop=True)

        frame = build_smc_frame(df, self.params)
        entry = simulate_lq_ob_last_entry(frame, self.params)
        self.last_debug["entry"] = entry
        self.last_debug["pending_scan"] = True
        if not entry:
            return TradeSignal.hold("smc_no_setup", atr=float(frame["ATR"].iloc[-1] or 0))

        action = ACTION_BUY if entry["side"] == "BUY" else ACTION_SELL
        return TradeSignal(
            action=action,
            reason=str(entry["tag"]),
            price=float(entry["price"]),
            stop_loss=float(entry["sl"]),
            take_profit=float(entry["tp"]),
            bias="bullish" if action == ACTION_BUY else "bearish",
            strength=float(entry.get("rr") or 2.0),
            meta={
                "smc": entry,
                "ob_top": entry["ob_top"],
                "ob_bottom": entry["ob_bottom"],
                "trailing_stop_points": 0,
                "max_hold_seconds": float(self.params.get("max_hold_seconds") or 0),
            },
        )


@register("smc_lq_ob")
def build_smc_lq_ob(**params: Any) -> SmcLqObStrategy:
    return SmcLqObStrategy(**params)


@register("smc")
def build_smc_alias(**params: Any) -> SmcLqObStrategy:
    return SmcLqObStrategy(**params)
