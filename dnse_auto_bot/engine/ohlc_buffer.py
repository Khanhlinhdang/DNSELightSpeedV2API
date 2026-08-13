#!/usr/bin/env python3
"""
In-memory OHLC series: REST seed + WebSocket incremental updates.

Schema matches DerivativeTrading.get_ohlc(): {t,o,h,l,c,v,symbol,resolution,...}
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def estimate_max_bars(resolution: str, lookback_days: int) -> int:
    """Rough bar capacity for lookback window + slack."""
    res = str(resolution or "5").strip().upper()
    minutes = {
        "1": 1,
        "3": 3,
        "5": 5,
        "15": 15,
        "30": 30,
        "1H": 60,
        "60": 60,
        "1D": 1440,
        "1W": 10080,
    }.get(res, 5)
    # ~8h session / day for futures day+night slack
    bars_per_day = max(1, int((16 * 60) / minutes))
    return max(100, int(lookback_days) * bars_per_day + 50)


@dataclass
class OhlcBarSeries:
    """Single symbol+resolution OHLC ring-ish buffer (trim from left)."""

    symbol: str
    resolution: str
    max_bars: int = 500
    t: List[int] = field(default_factory=list)
    o: List[float] = field(default_factory=list)
    h: List[float] = field(default_factory=list)
    l: List[float] = field(default_factory=list)
    c: List[float] = field(default_factory=list)
    v: List[float] = field(default_factory=list)
    seeded_at: float = 0.0
    last_rest_at: float = 0.0
    stale: bool = True
    contract: Optional[str] = None

    @property
    def is_ready(self) -> bool:
        return bool(self.t) and not self.stale

    @property
    def last_bar_time(self) -> Optional[int]:
        return int(self.t[-1]) if self.t else None

    def mark_stale(self) -> None:
        self.stale = True

    def needs_reconcile(self, now: Optional[float] = None, interval_sec: float = 600.0) -> bool:
        if interval_sec <= 0:
            return False
        now = now if now is not None else time.time()
        if not self.last_rest_at:
            return True
        return (now - self.last_rest_at) >= float(interval_sec)

    def _trim(self) -> None:
        n = len(self.t)
        if n <= self.max_bars:
            return
        cut = n - self.max_bars
        self.t = self.t[cut:]
        self.o = self.o[cut:]
        self.h = self.h[cut:]
        self.l = self.l[cut:]
        self.c = self.c[cut:]
        self.v = self.v[cut:]

    def seed_from_rest(self, payload: Dict[str, Any]) -> None:
        """Replace series from REST get_ohlc payload."""
        times = [int(x) for x in (payload.get("t") or [])]
        self.t = times
        self.o = [float(x) for x in (payload.get("o") or [])]
        self.h = [float(x) for x in (payload.get("h") or [])]
        self.l = [float(x) for x in (payload.get("l") or [])]
        self.c = [float(x) for x in (payload.get("c") or [])]
        self.v = [float(x) for x in (payload.get("v") or [])]
        # Align lengths to min
        n = min(len(self.t), len(self.o), len(self.h), len(self.l), len(self.c), len(self.v))
        self.t = self.t[:n]
        self.o = self.o[:n]
        self.h = self.h[:n]
        self.l = self.l[:n]
        self.c = self.c[:n]
        self.v = self.v[:n]
        if payload.get("symbol"):
            self.symbol = str(payload.get("symbol"))
        if payload.get("contract"):
            self.contract = str(payload.get("contract"))
        if payload.get("resolution"):
            self.resolution = str(payload.get("resolution"))
        now = time.time()
        self.seeded_at = now
        self.last_rest_at = now
        self.stale = False
        self._trim()

    def merge_rest_tail(self, payload: Dict[str, Any]) -> None:
        """Merge REST bars from backfill (upsert by time, keep chronological)."""
        times = [int(x) for x in (payload.get("t") or [])]
        if not times:
            self.last_rest_at = time.time()
            self.stale = False
            return
        o = [float(x) for x in (payload.get("o") or [])]
        h = [float(x) for x in (payload.get("h") or [])]
        l = [float(x) for x in (payload.get("l") or [])]
        c = [float(x) for x in (payload.get("c") or [])]
        v = [float(x) for x in (payload.get("v") or [])]
        n = min(len(times), len(o), len(h), len(l), len(c), len(v))
        index = {tt: i for i, tt in enumerate(self.t)}
        for i in range(n):
            tt = times[i]
            if tt in index:
                j = index[tt]
                self.o[j] = o[i]
                self.h[j] = h[i]
                self.l[j] = l[i]
                self.c[j] = c[i]
                self.v[j] = v[i]
            else:
                self.t.append(tt)
                self.o.append(o[i])
                self.h.append(h[i])
                self.l.append(l[i])
                self.c.append(c[i])
                self.v.append(v[i])
        # Re-sort by time if needed
        order = sorted(range(len(self.t)), key=lambda k: self.t[k])
        self.t = [self.t[k] for k in order]
        self.o = [self.o[k] for k in order]
        self.h = [self.h[k] for k in order]
        self.l = [self.l[k] for k in order]
        self.c = [self.c[k] for k in order]
        self.v = [self.v[k] for k in order]
        self.last_rest_at = time.time()
        self.stale = False
        self._trim()

    def upsert_forming(
        self,
        bar_time: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
    ) -> None:
        """Update in-progress bar (same t) or append newer forming bar."""
        bar_time = int(bar_time)
        if not self.t:
            self.t.append(bar_time)
            self.o.append(float(open_))
            self.h.append(float(high))
            self.l.append(float(low))
            self.c.append(float(close))
            self.v.append(float(volume))
            self._trim()
            return
        last_t = int(self.t[-1])
        if bar_time == last_t:
            self.o[-1] = float(open_)
            self.h[-1] = float(high)
            self.l[-1] = float(low)
            self.c[-1] = float(close)
            self.v[-1] = float(volume)
        elif bar_time > last_t:
            self.t.append(bar_time)
            self.o.append(float(open_))
            self.h.append(float(high))
            self.l.append(float(low))
            self.c.append(float(close))
            self.v.append(float(volume))
            self._trim()
        else:
            # Older/out-of-order: find and update if present
            for i, tt in enumerate(self.t):
                if int(tt) == bar_time:
                    self.o[i] = float(open_)
                    self.h[i] = float(high)
                    self.l[i] = float(low)
                    self.c[i] = float(close)
                    self.v[i] = float(volume)
                    return

    def finalize_closed(
        self,
        bar_time: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
    ) -> None:
        """Finalize a closed bar: overwrite same t or append if newer."""
        self.upsert_forming(bar_time, open_, high, low, close, volume)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "contract": self.contract,
            "resolution": self.resolution,
            "t": list(self.t),
            "o": list(self.o),
            "h": list(self.h),
            "l": list(self.l),
            "c": list(self.c),
            "v": list(self.v),
            "source": "ohlc_buffer",
        }

    def to_persist_dict(self) -> Dict[str, Any]:
        return {
            **self.to_dict(),
            "source": "ohlc_persist",
            "max_bars": self.max_bars,
            "seeded_at": self.seeded_at,
            "last_rest_at": self.last_rest_at,
            "saved_at": time.time(),
        }

    @classmethod
    def from_persist_dict(cls, data: Dict[str, Any]) -> "OhlcBarSeries":
        ser = cls(
            symbol=str(data.get("symbol") or ""),
            resolution=str(data.get("resolution") or "5"),
            max_bars=int(data.get("max_bars") or 500),
            contract=data.get("contract"),
        )
        ser.seed_from_rest(data)
        ser.seeded_at = float(data.get("seeded_at") or ser.seeded_at or 0.0)
        ser.last_rest_at = float(data.get("last_rest_at") or 0.0)
        # Force REST reconcile on next eval — disk is a cache, not live truth.
        ser.stale = True
        return ser


class OhlcBufferStore:
    """Multi-symbol/resolution store with WS symbol alias lookup."""

    def __init__(
        self,
        default_lookback_days: int = 5,
        persist_dir: Optional[Path] = None,
        *,
        min_save_interval_sec: float = 15.0,
    ):
        self.default_lookback_days = int(default_lookback_days)
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self.min_save_interval_sec = float(min_save_interval_sec)
        self._series: Dict[Tuple[str, str], OhlcBarSeries] = {}
        # alias (upper) -> logical key (symbol_upper, resolution)
        self._aliases: Dict[str, Tuple[str, str]] = {}
        self._last_save_at: Dict[Tuple[str, str], float] = {}
        if self.persist_dir:
            self.persist_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _key(symbol: str, resolution: str) -> Tuple[str, str]:
        return str(symbol).strip().upper(), str(resolution).strip()

    def get(self, symbol: str, resolution: str) -> Optional[OhlcBarSeries]:
        return self._series.get(self._key(symbol, resolution))

    def get_or_create(
        self,
        symbol: str,
        resolution: str,
        *,
        lookback_days: Optional[int] = None,
        max_bars: Optional[int] = None,
    ) -> OhlcBarSeries:
        k = self._key(symbol, resolution)
        ser = self._series.get(k)
        if ser is None:
            lb = lookback_days if lookback_days is not None else self.default_lookback_days
            ser = OhlcBarSeries(
                symbol=k[0],
                resolution=k[1],
                max_bars=int(max_bars or estimate_max_bars(k[1], lb)),
            )
            self._series[k] = ser
            self.register_alias(k[0], k[0], k[1])
        return ser

    def register_alias(self, alias: str, symbol: str, resolution: str) -> None:
        if not alias:
            return
        self._aliases[str(alias).strip().upper()] = self._key(symbol, resolution)

    def resolve_series(
        self,
        ws_symbol: str,
        resolution: Optional[str] = None,
    ) -> Optional[OhlcBarSeries]:
        alias = str(ws_symbol or "").strip().upper()
        if not alias:
            return None
        hit = self._aliases.get(alias)
        if hit:
            return self._series.get(hit)
        if resolution is not None:
            return self._series.get(self._key(alias, resolution))
        # Ambiguous: first series matching symbol part of key
        for (sym, _res), ser in self._series.items():
            if sym == alias or (ser.contract and ser.contract.upper() == alias):
                return ser
        return None

    def mark_all_stale(self) -> None:
        for ser in self._series.values():
            ser.mark_stale()

    def apply_ws_ohlc(self, payload: Any, *, closed: bool = False) -> Optional[OhlcBarSeries]:
        """Apply WS Ohlc model or dict. Returns series if updated."""
        if payload is None:
            return None
        if hasattr(payload, "symbol"):
            sym = getattr(payload, "symbol", None)
            res = getattr(payload, "resolution", None)
            bar_t = getattr(payload, "time", None)
            o = getattr(payload, "open", None)
            h = getattr(payload, "high", None)
            l = getattr(payload, "low", None)
            c = getattr(payload, "close", None)
            v = getattr(payload, "volume", None)
        elif isinstance(payload, dict):
            sym = payload.get("symbol")
            res = payload.get("resolution")
            bar_t = payload.get("time") or payload.get("t")
            o = payload.get("open", payload.get("o"))
            h = payload.get("high", payload.get("h"))
            l = payload.get("low", payload.get("l"))
            c = payload.get("close", payload.get("c"))
            v = payload.get("volume", payload.get("v"))
        else:
            return None
        if sym is None or bar_t is None:
            return None
        ser = self.resolve_series(str(sym), str(res) if res is not None else None)
        if ser is None:
            logger.debug("ohlc_buffer: no series for ws symbol=%s res=%s", sym, res)
            return None
        fn = ser.finalize_closed if closed else ser.upsert_forming
        fn(
            int(bar_t),
            float(o or 0),
            float(h or 0),
            float(l or 0),
            float(c or 0),
            float(v or 0),
        )
        if closed:
            self.save_series(ser, force=False)
        return ser

    def persist_path(self, symbol: str, resolution: str) -> Optional[Path]:
        if self.persist_dir is None:
            return None
        safe = f"{symbol}_{resolution}.json".replace("/", "_").replace("\\", "_")
        return self.persist_dir / safe

    def load_series(self, symbol: str, resolution: str) -> Optional[OhlcBarSeries]:
        path = self.persist_path(symbol, resolution)
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("ohlc persist load failed %s: %s", path, exc)
            return None
        if not (data.get("t") or []):
            return None
        ser = OhlcBarSeries.from_persist_dict(data)
        k = self._key(symbol, resolution)
        ser.symbol = k[0]
        ser.resolution = k[1]
        self._series[k] = ser
        self.register_alias(k[0], k[0], k[1])
        return ser

    def save_series(self, ser: OhlcBarSeries, *, force: bool = False) -> bool:
        if self.persist_dir is None or not ser.t:
            return False
        k = self._key(ser.symbol, ser.resolution)
        now = time.time()
        last = self._last_save_at.get(k, 0.0)
        if not force and (now - last) < self.min_save_interval_sec:
            return False
        path = self.persist_path(ser.symbol, ser.resolution)
        if path is None:
            return False
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(ser.to_persist_dict(), ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, path)
            self._last_save_at[k] = now
            return True
        except OSError as exc:
            logger.warning("ohlc persist save failed %s: %s", path, exc)
            try:
                tmp.unlink()
            except OSError:
                pass
            return False

    def save_all(self, *, force: bool = True) -> int:
        n = 0
        for ser in self._series.values():
            if self.save_series(ser, force=force):
                n += 1
        return n

    def load_all(self, specs: List[Any]) -> int:
        """Load persisted series for enabled symbol specs (symbol, resolution)."""
        n = 0
        for spec in specs or []:
            symbol = getattr(spec, "symbol", None) or (spec[0] if isinstance(spec, (list, tuple)) else spec)
            resolution = getattr(spec, "resolution", None) or (spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 else "5")
            ser = self.load_series(str(symbol), str(resolution))
            if ser is not None:
                n += 1
        return n

    def snapshot(self) -> Dict[str, Any]:
        return {
            "persist_dir": str(self.persist_dir) if self.persist_dir else None,
            "n_series": len(self._series),
            "bars": {f"{k[0]}_{k[1]}": len(s.t) for k, s in self._series.items()},
        }
