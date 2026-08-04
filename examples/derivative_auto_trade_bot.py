#!/usr/bin/env python3
"""
Professional DNSE derivative auto-trade bot using :class:`DerivativeTrading`.

Architecture
------------
1. ``BotConfig``       — symbol, EMA periods, sizing, live/paper flags
2. ``EmaStrategy``     — pure signal engine (BUY / SELL / HOLD)
3. ``DerivativeAutoBot`` — orchestration: data → signal → risk → order → report

Modes
-----
- ``paper`` (default): compute signals + snapshot, never places orders
- ``live``: OTP → place LO near market (or passive for API smoke) when signal fires
- ``smoke``: one far-from-market LO then wait/cancel (or accept Rejected on margin)

Env
---
  DERIV_SYMBOL=VN30F1M
  BOT_MODE=paper|live|smoke
  EMA_FAST=9  EMA_SLOW=21  OHLC_RESOLUTION=5
  BOT_QTY=1
  BOT_POLL_SECONDS=60
  BOT_MAX_LOOPS=1          # 1 = single shot; >1 = polling loop
  SKIP_TOKEN=1             # paper mode without OTP
  TRADING_TOKEN=...        # reuse token
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from dnse_derivative_trading import (
    DNSEAPIError,
    DerivativeTrading,
    OrderValidationError,
    RiskConfig,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("deriv_bot")

OUT_PATH = ROOT / "examples" / "derivative_auto_trade_results.json"


# ---------------------------------------------------------------------------
# Config + strategy
# ---------------------------------------------------------------------------
@dataclass
class BotConfig:
    symbol: str = "VN30F1M"
    mode: str = "paper"  # paper | live | smoke
    ema_fast: int = 9
    ema_slow: int = 21
    resolution: str = "5"
    lookback_days: int = 5
    quantity: int = 1
    max_quantity: int = 1
    poll_seconds: float = 60.0
    max_loops: int = 1
    aggressive_ticks: int = 0
    use_passive_price: bool = False  # True → floor/ceiling (API smoke)
    require_affordable: bool = True
    obtain_token: bool = True


@dataclass
class Signal:
    action: str  # BUY | SELL | HOLD
    reason: str
    ema_fast: Optional[float] = None
    ema_slow: Optional[float] = None
    last_close: Optional[float] = None
    bias: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EmaStrategy:
    """Classic EMA crossover — independent of broker I/O."""

    def __init__(self, fast: int = 9, slow: int = 21):
        if fast >= slow:
            raise ValueError("ema_fast must be < ema_slow")
        self.fast = fast
        self.slow = slow

    @staticmethod
    def ema(values: List[float], period: int) -> List[Optional[float]]:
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

    def evaluate(self, closes: List[float]) -> Signal:
        if len(closes) < self.slow + 1:
            return Signal("HOLD", "insufficient_bars", last_close=closes[-1] if closes else None)
        fast_s = self.ema(closes, self.fast)
        slow_s = self.ema(closes, self.slow)
        pairs = [
            (i, fast_s[i], slow_s[i])
            for i in range(len(closes))
            if fast_s[i] is not None and slow_s[i] is not None
        ]
        if len(pairs) < 2:
            return Signal("HOLD", "insufficient_ema")
        _, f1, s1 = pairs[-2]
        _, f2, s2 = pairs[-1]
        meta = {
            "ema_fast_prev": f1,
            "ema_slow_prev": s1,
            "ema_fast": f2,
            "ema_slow": s2,
            "last_close": closes[-1],
        }
        if f1 <= s1 and f2 > s2:
            return Signal("BUY", "ema_cross_up", f2, s2, closes[-1], "bullish", meta)
        if f1 >= s1 and f2 < s2:
            return Signal("SELL", "ema_cross_down", f2, s2, closes[-1], "bearish", meta)
        bias = "bullish" if f2 > s2 else "bearish" if f2 < s2 else "neutral"
        return Signal("HOLD", "no_cross", f2, s2, closes[-1], bias, meta)


# ---------------------------------------------------------------------------
# Bot orchestrator
# ---------------------------------------------------------------------------
class DerivativeAutoBot:
    """
    End-to-end auto-trade loop on DNSE derivatives via :class:`DerivativeTrading`.

    Usage::

        bot = DerivativeAutoBot(BotConfig(symbol=\"VN30F1M\", mode=\"paper\"))
        report = bot.run()
    """

    def __init__(self, config: Optional[BotConfig] = None):
        self.config = config or BotConfig()
        self.strategy = EmaStrategy(self.config.ema_fast, self.config.ema_slow)
        self.trader = DerivativeTrading(
            default_symbol=self.config.symbol,
            risk=RiskConfig(
                max_quantity=self.config.max_quantity,
                default_quantity=self.config.quantity,
                require_affordable=self.config.require_affordable,
                allow_qmax_warning=not self.config.require_affordable,
            ),
        )
        self.report: Dict[str, Any] = {
            "started_at": _now(),
            "config": asdict(self.config),
            "loops": [],
        }

    def run(self) -> Dict[str, Any]:
        log.info(
            "Starting bot symbol=%s mode=%s loops=%s",
            self.config.symbol,
            self.config.mode,
            self.config.max_loops,
        )
        # Warm symbol cache + inventory
        instruments = self.trader.list_instruments(enrich_quotes=True)
        self.report["instruments"] = [
            {
                "symbol_type": r.get("symbolType"),
                "contract": r.get("symbol"),
                "name": r.get("name"),
            }
            for r in instruments
        ]
        resolved = self.trader.resolve(self.config.symbol)
        self.report["resolved"] = resolved.to_dict()
        log.info("Resolved %s → contract=%s", resolved.trading, resolved.contract)

        if self.config.mode in {"live", "smoke"} and self.config.obtain_token:
            if os.getenv("SKIP_TOKEN", "").strip() in {"1", "true", "TRUE"}:
                log.warning("SKIP_TOKEN set — live/smoke may fail without token")
            else:
                self.trader.ensure_trading_token()
                self.report["token_ok"] = True

        for i in range(max(1, self.config.max_loops)):
            loop_report = self._run_once(i)
            self.report["loops"].append(loop_report)
            if i + 1 < self.config.max_loops:
                time.sleep(self.config.poll_seconds)

        self.report["finished_at"] = _now()
        self.report["events"] = self.trader.events
        OUT_PATH.write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        log.info("Wrote %s", OUT_PATH)
        self._print_summary()
        return self.report

    def _run_once(self, loop_idx: int) -> Dict[str, Any]:
        cfg = self.config
        out: Dict[str, Any] = {"loop": loop_idx, "ts": _now()}
        log.info("=== loop %s ===", loop_idx)

        snap = self.trader.snapshot(cfg.symbol)
        out["snapshot"] = {
            "resolved": snap["resolved"],
            "last_price": snap["last_price"],
            "quote": {k: snap["quote"].get(k) for k in ("bid", "ask")} if snap.get("quote") else None,
            "ppse": {
                "qmax_buy": snap["ppse"]["qmax_buy"],
                "qmax_sell": snap["ppse"]["qmax_sell"],
                "remain_secure": snap["balances"]["remain_secure"],
            },
            "session": snap["session"],
            "n_positions": len(snap["positions"]),
            "n_orders": len(snap["orders"]),
            "limits": {
                "floor": snap["limits"]["floor"],
                "ceiling": snap["limits"]["ceiling"],
                "tradable": snap["limits"]["security_status"],
            },
        }

        ohlc = self.trader.get_ohlc(
            cfg.symbol,
            resolution=cfg.resolution,
            lookback_days=cfg.lookback_days,
        )
        signal = self.strategy.evaluate(ohlc["c"])
        out["ohlc_bars"] = len(ohlc["c"])
        out["signal"] = signal.to_dict()
        log.info("Signal %s (%s) close=%s", signal.action, signal.reason, signal.last_close)

        if cfg.mode == "paper":
            out["execution"] = {"skipped": True, "reason": "paper_mode"}
            return out

        if cfg.mode == "smoke":
            out["execution"] = self._execute_smoke(signal)
            return out

        # live
        out["execution"] = self._execute_live(signal)
        return out

    def _side_from_signal(self, signal: Signal) -> Optional[str]:
        if signal.action == "BUY":
            return "NB"
        if signal.action == "SELL":
            return "NS"
        return None

    def _pick_price(self, side: str) -> float:
        if self.config.use_passive_price:
            return self.trader.passive_order_price(side, self.config.symbol)
        return self.trader.market_order_price(
            side,
            self.config.symbol,
            aggressive_ticks=self.config.aggressive_ticks,
        )

    def _execute_smoke(self, signal: Signal) -> Dict[str, Any]:
        """API lifecycle smoke: place far LO → wait → cancel if still open."""
        side = self._side_from_signal(signal) or "NB"
        price = self.trader.passive_order_price(side, self.config.symbol)
        result: Dict[str, Any] = {"mode": "smoke", "side": side, "price": price}
        # Temporarily relax affordability so we capture exchange rejection codes.
        prev = self.trader.risk.require_affordable
        self.trader.risk.require_affordable = False
        self.trader.risk.allow_qmax_warning = True
        try:
            placed = self.trader.place(
                side,
                price,
                self.config.quantity,
                symbol=self.config.symbol,
            )
            result["place"] = {
                "order_id": placed.get("order_id"),
                "status": placed.get("status"),
                "body": placed.get("body"),
                "warnings": placed.get("warnings"),
            }
            oid = placed.get("order_id")
            if oid:
                detail = self.trader.wait_order(oid, timeout=8.0)
                result["detail"] = detail
                st = str(detail.get("orderStatus") or "")
                if st in {"Pending", "New", "PartiallyFilled"}:
                    result["cancel"] = self.trader.cancel(oid)
                else:
                    result["cancel"] = {"skipped": True, "orderStatus": st, "error": detail.get("error")}
        except (DNSEAPIError, OrderValidationError, ValueError) as exc:
            result["error"] = str(exc)
            result["body"] = getattr(exc, "body", None)
        finally:
            self.trader.risk.require_affordable = prev
        # Flatten any accidental fill
        result["flatten"] = self.trader.flatten(self.config.symbol)
        result["balances_after"] = self.trader.get_balances()
        return result

    def _execute_live(self, signal: Signal) -> Dict[str, Any]:
        side = self._side_from_signal(signal)
        result: Dict[str, Any] = {"mode": "live", "side": side}
        if side is None:
            result["skipped"] = True
            result["reason"] = f"no_entry_signal ({signal.reason}, bias={signal.bias})"
            return result

        # Position netting: if long and SELL → close; if short and BUY → close.
        pos = self.trader.get_position(self.config.symbol)
        if pos:
            result["existing_position"] = pos
            # Heuristic: close via close_position when signal reverses.
            side_pos = str(pos.get("side") or pos.get("positionSide") or "").upper()
            reverse = (side == "NS" and "LONG" in side_pos) or (side == "NB" and "SHORT" in side_pos)
            # Also handle DNSE quantity sign if present.
            qty = float(pos.get("quantity") or pos.get("openQuantity") or 0)
            if qty and ((qty > 0 and side == "NS") or (qty < 0 and side == "NB")):
                reverse = True
            if reverse and pos.get("id") is not None:
                try:
                    result["close"] = self.trader.close_position(pos["id"])
                    return result
                except DNSEAPIError as exc:
                    result["close_error"] = str(exc)

        price = self._pick_price(side)
        result["price"] = price
        afford = self.trader.can_afford(side, self.config.quantity, self.config.symbol, price)
        result["afford"] = afford
        if not afford["ok"] and self.config.require_affordable:
            result["skipped"] = True
            result["reason"] = "insufficient_margin"
            return result

        try:
            placed = self.trader.place(
                side,
                price,
                self.config.quantity,
                symbol=self.config.symbol,
            )
            result["place"] = {
                "order_id": placed.get("order_id"),
                "status": placed.get("status"),
                "body": placed.get("body"),
            }
            oid = placed.get("order_id")
            if oid:
                result["detail"] = self.trader.wait_order(oid, timeout=15.0)
        except (DNSEAPIError, OrderValidationError, ValueError) as exc:
            result["error"] = str(exc)
            result["body"] = getattr(exc, "body", None)
        result["balances_after"] = self.trader.get_balances()
        result["positions_after"] = self.trader.get_positions()
        return result

    def _print_summary(self) -> None:
        print("\n========== DERIVATIVE AUTO BOT SUMMARY ==========")
        print(f"Symbol   : {self.report.get('resolved')}")
        print(f"Mode     : {self.config.mode}")
        print(f"Loops    : {len(self.report.get('loops') or [])}")
        for loop in self.report.get("loops") or []:
            sig = loop.get("signal") or {}
            exe = loop.get("execution") or {}
            print(
                f"  loop={loop.get('loop')} signal={sig.get('action')} "
                f"({sig.get('reason')}) exec={ {k: exe.get(k) for k in ('mode','side','skipped','reason','order_id','error') if k in exe or exe.get(k) is not None} }"
            )
            if exe.get("place"):
                print(f"    place={exe.get('place')}")
            if exe.get("detail"):
                d = exe["detail"]
                print(
                    f"    detail status={d.get('orderStatus')} error={d.get('error')} "
                    f"id={d.get('id')}"
                )
        print(f"Results  : {OUT_PATH}")
        print("=================================================\n")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def config_from_env() -> BotConfig:
    mode = os.getenv("BOT_MODE", "paper").strip().lower()
    return BotConfig(
        symbol=os.getenv("DERIV_SYMBOL", "VN30F1M").strip().upper(),
        mode=mode if mode in {"paper", "live", "smoke"} else "paper",
        ema_fast=int(os.getenv("EMA_FAST", "9")),
        ema_slow=int(os.getenv("EMA_SLOW", "21")),
        resolution=os.getenv("OHLC_RESOLUTION", "5"),
        lookback_days=int(os.getenv("OHLC_LOOKBACK_DAYS", "5")),
        quantity=int(os.getenv("BOT_QTY", "1")),
        max_quantity=int(os.getenv("BOT_MAX_QTY", "1")),
        poll_seconds=float(os.getenv("BOT_POLL_SECONDS", "60")),
        max_loops=int(os.getenv("BOT_MAX_LOOPS", "1")),
        aggressive_ticks=int(os.getenv("BOT_AGGRESSIVE_TICKS", "0")),
        use_passive_price=os.getenv("BOT_PASSIVE", "").strip() in {"1", "true", "TRUE"},
        require_affordable=os.getenv("BOT_REQUIRE_AFFORDABLE", "1").strip()
        not in {"0", "false", "FALSE"},
        obtain_token=os.getenv("SKIP_TOKEN", "").strip() not in {"1", "true", "TRUE"},
    )


def main() -> int:
    cfg = config_from_env()
    # CLI override: python examples/derivative_auto_trade_bot.py smoke
    if len(sys.argv) > 1 and sys.argv[1] in {"paper", "live", "smoke"}:
        cfg.mode = sys.argv[1]
    bot = DerivativeAutoBot(cfg)
    try:
        bot.run()
    except Exception as exc:
        log.exception("Bot failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
