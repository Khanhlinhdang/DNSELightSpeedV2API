#!/usr/bin/env python3
"""Versioned bot configuration (JSON) for dnse_auto_bot engine."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

PKG_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PKG_ROOT / "configs" / "default.json"


@dataclass
class SymbolSpec:
    symbol: str
    resolution: str = "5"
    enabled: bool = True
    strategy: Optional[str] = None  # override global strategy name
    strategy_params: Dict[str, Any] = field(default_factory=dict)
    max_qty: Optional[int] = None
    max_loss_points: Optional[float] = None
    weight: float = 1.0

    @classmethod
    def from_any(cls, item: Any) -> "SymbolSpec":
        if isinstance(item, str):
            raw = item.strip().upper()
            if "_" in raw:
                sym, res = raw.rsplit("_", 1)
                return cls(symbol=sym, resolution=res)
            return cls(symbol=raw)
        if isinstance(item, dict):
            return cls(
                symbol=str(item.get("symbol") or "").strip().upper(),
                resolution=str(item.get("resolution") or item.get("tf") or "5"),
                enabled=bool(item.get("enabled", True)),
                strategy=(str(item["strategy"]).strip().lower() if item.get("strategy") else None),
                strategy_params=dict(item.get("strategy_params") or item.get("params") or {}),
                max_qty=int(item["max_qty"]) if item.get("max_qty") is not None else None,
                max_loss_points=float(item["max_loss_points"]) if item.get("max_loss_points") is not None else None,
                weight=float(item.get("weight") or 1.0),
            )
        raise ValueError(f"Invalid symbol spec: {item!r}")


@dataclass
class StrategySpec:
    name: str = "ema"
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class EngineConfig:
    """Full engine configuration loaded from JSON + env overrides."""

    version: int = 1
    mode: str = "paper"  # paper | live | smoke | forever
    symbols: List[SymbolSpec] = field(default_factory=lambda: [SymbolSpec("VN30F1M")])
    strategy: StrategySpec = field(default_factory=StrategySpec)
    risk_profile: str = "balanced"
    risk_overrides: Dict[str, Any] = field(default_factory=dict)
    lookback_days: int = 5
    poll_seconds: float = 60.0
    max_loops: int = 1
    aggressive_ticks: int = 0
    use_passive_price: bool = False
    obtain_token: bool = True
    enable_websocket: bool = True
    ws_max_retries: int = 0
    heartbeat_seconds: float = 30.0
    reconcile_seconds: float = 120.0
    closed_bar_only: Optional[bool] = None
    execution_workers: int = 1
    paper_slippage_ticks: float = 0.0
    paper_fee_points: float = 0.0
    paper_qmax: int = 100
    alerts: Dict[str, Any] = field(default_factory=dict)
    runtime_dir: str = str(PKG_ROOT / "runtime")
    results_path: str = str(PKG_ROOT / "examples" / "derivative_auto_trade_results.json")
    use_instance_lock: bool = True
    # Market gates / safety
    require_session: bool = False  # soft default; live profile enables
    require_tradable: bool = True
    max_quote_age_ms: float = 0.0
    symbol_allowlist: List[str] = field(default_factory=list)
    max_places_per_hour: int = 60
    max_notional_per_day: float = 0.0  # 0 = off (points * qty * point_value)
    point_value_vnd: float = 100_000.0
    order_timeout_sec: float = 15.0
    chase_ticks: int = 0
    min_place_interval_sec: float = 0.35
    reconcile_cancel_orphans: bool = False
    oms_resume_on_startup: bool = True
    flatten_on_kill: bool = True
    event_driven_bars: bool = False
    min_strategy_bars: int = 0
    # Live: push SL/TP to DNSE pnl-configs instead of bot-polled hard exits.
    use_exchange_tp_sl: bool = True
    # Wait outside trading hours (weekends / holidays / night) then resume.
    wait_for_session: bool = True
    session_product_group: str = "FIO"
    session_board_id: str = "G1"
    include_night_session: bool = True
    session_poll_open_sec: float = 60.0
    session_poll_closed_sec: float = 180.0
    session_poll_weekend_sec: float = 900.0
    session_poll_lunch_sec: float = 60.0
    # Historic seed + WS incremental OHLC (opt-in; default REST every eval).
    ohlc_ws_buffer: bool = False
    ohlc_rest_reconcile_sec: float = 600.0
    ohlc_persist: bool = True
    # Safety upgrades
    gate_fail_closed: Optional[bool] = None  # None → True for live/smoke, False for paper
    reconcile_fail_threshold: int = 5
    reconcile_pause_sec: float = 120.0
    arm_when_funded: bool = True
    dynamic_size_to_qmax: bool = False
    affordability_check_sec: float = 15.0
    strict_config: bool = False
    extras: Dict[str, Any] = field(default_factory=dict)

    def effective_gate_fail_closed(self) -> bool:
        if self.gate_fail_closed is not None:
            return bool(self.gate_fail_closed)
        return str(self.mode or "").lower() in {"live", "smoke"}

    @property
    def primary_symbol(self) -> str:
        for s in self.symbols:
            if s.enabled:
                return s.symbol
        return self.symbols[0].symbol if self.symbols else "VN30F1M"

    @property
    def symbol(self) -> str:
        return self.primary_symbol

    @property
    def resolution(self) -> str:
        for s in self.symbols:
            if s.enabled:
                return s.resolution
        return self.symbols[0].resolution if self.symbols else "5"

    def enabled_symbols(self) -> List[SymbolSpec]:
        return [s for s in self.symbols if s.enabled]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["symbols"] = [asdict(s) for s in self.symbols]
        d["strategy"] = asdict(self.strategy)
        d["symbol"] = self.symbol
        d["resolution"] = self.resolution
        return d

    def config_hash(self) -> str:
        import hashlib

        raw = json.dumps(self.to_dict(), sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EngineConfig":
        data = dict(data or {})
        symbols_raw = data.pop("symbols", None)
        top_resolution = data.pop("resolution", None)
        if symbols_raw is None and data.get("symbol"):
            symbols_raw = [data.pop("symbol")]
        else:
            data.pop("symbol", None)
        strategy_raw = data.pop("strategy", {}) or {}
        if isinstance(strategy_raw, str):
            strategy = StrategySpec(name=strategy_raw)
        else:
            strategy = StrategySpec(
                name=str(strategy_raw.get("name") or "ema"),
                params=dict(strategy_raw.get("params") or {}),
            )
        symbols = [SymbolSpec.from_any(x) for x in (symbols_raw or ["VN30F1M"])]
        if top_resolution:
            for s in symbols:
                s.resolution = str(top_resolution)
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        # Keys already popped above are not "unknown"
        reserved = {"symbols", "resolution", "symbol", "strategy"}
        unknown = [k for k in data.keys() if k not in known and k not in reserved]
        if unknown:
            msg = f"EngineConfig unknown keys ignored: {unknown}"
            strict = bool(data.get("strict_config")) or (
                str(os.getenv("BOT_STRICT_CONFIG", "")).strip().lower() in {"1", "true", "yes"}
            )
            if strict:
                raise ValueError(msg)
            logger.warning(msg)
        kwargs = {k: v for k, v in data.items() if k in known}
        return cls(symbols=symbols, strategy=strategy, **kwargs)

    @classmethod
    def of(cls, **kwargs: Any) -> "EngineConfig":
        return cls.from_dict(kwargs)


def load_config(
    path: Optional[Union[str, Path]] = None,
    *,
    overrides: Optional[Dict[str, Any]] = None,
    apply_env: bool = True,
) -> EngineConfig:
    cfg_path = Path(path) if path else Path(os.getenv("BOT_CONFIG", str(DEFAULT_CONFIG_PATH)))
    raw: Dict[str, Any] = {}
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if overrides:
        raw = _deep_merge(raw, overrides)
    cfg = EngineConfig.from_dict(raw)
    if apply_env:
        cfg = apply_env_overrides(cfg)
    return cfg


def apply_env_overrides(cfg: EngineConfig) -> EngineConfig:
    mode = os.getenv("BOT_MODE", "").strip().lower()
    if mode in {"paper", "live", "smoke", "forever"}:
        cfg.mode = "live" if mode == "forever" else mode
    if os.getenv("DERIV_SYMBOL"):
        cfg.symbols = [SymbolSpec.from_any(os.getenv("DERIV_SYMBOL", "VN30F1M"))]
    if os.getenv("BOT_RISK_PROFILE"):
        cfg.risk_profile = os.getenv("BOT_RISK_PROFILE", cfg.risk_profile).strip().lower()
    if os.getenv("BOT_STRATEGY"):
        cfg.strategy.name = os.getenv("BOT_STRATEGY", cfg.strategy.name).strip().lower()
    if os.getenv("EMA_FAST"):
        cfg.strategy.params["fast"] = int(os.getenv("EMA_FAST", "9"))
    if os.getenv("EMA_SLOW"):
        cfg.strategy.params["slow"] = int(os.getenv("EMA_SLOW", "21"))
    if os.getenv("OHLC_RESOLUTION") and cfg.symbols:
        for s in cfg.symbols:
            s.resolution = os.getenv("OHLC_RESOLUTION", s.resolution)
    if os.getenv("OHLC_LOOKBACK_DAYS"):
        cfg.lookback_days = int(os.getenv("OHLC_LOOKBACK_DAYS", str(cfg.lookback_days)))
    if os.getenv("BOT_POLL_SECONDS"):
        cfg.poll_seconds = float(os.getenv("BOT_POLL_SECONDS", str(cfg.poll_seconds)))
    if os.getenv("BOT_MAX_LOOPS"):
        cfg.max_loops = int(os.getenv("BOT_MAX_LOOPS", str(cfg.max_loops)))
    if os.getenv("BOT_AGGRESSIVE_TICKS"):
        cfg.aggressive_ticks = int(os.getenv("BOT_AGGRESSIVE_TICKS", "0"))
    if os.getenv("BOT_PASSIVE", "").strip().lower() in {"1", "true", "yes"}:
        cfg.use_passive_price = True
    if os.getenv("BOT_WS_MAX_RETRIES"):
        cfg.ws_max_retries = int(os.getenv("BOT_WS_MAX_RETRIES", "0"))
    if os.getenv("BOT_EXECUTION_WORKERS"):
        cfg.execution_workers = int(os.getenv("BOT_EXECUTION_WORKERS", "1"))
    if os.getenv("BOT_PAPER_SLIPPAGE_TICKS"):
        cfg.paper_slippage_ticks = float(os.getenv("BOT_PAPER_SLIPPAGE_TICKS", "0"))
    # SKIP_TOKEN removed: live/smoke always use email OTP when obtain_token=True
    if os.getenv("BOT_ENABLE_WS", "").strip().lower() in {"0", "false", "no"}:
        cfg.enable_websocket = False
    if os.getenv("BOT_INSTANCE_LOCK", "").strip().lower() in {"0", "false", "no"}:
        cfg.use_instance_lock = False
    if os.getenv("BOT_REQUIRE_SESSION", "").strip().lower() in {"1", "true", "yes"}:
        cfg.require_session = True
    if os.getenv("BOT_REQUIRE_SESSION", "").strip().lower() in {"0", "false", "no"}:
        cfg.require_session = False
    if os.getenv("BOT_MAX_QUOTE_AGE_MS"):
        cfg.max_quote_age_ms = float(os.getenv("BOT_MAX_QUOTE_AGE_MS", "0"))
    if os.getenv("BOT_SYMBOL_ALLOWLIST"):
        cfg.symbol_allowlist = [
            x.strip().upper() for x in os.getenv("BOT_SYMBOL_ALLOWLIST", "").split(",") if x.strip()
        ]
    if os.getenv("BOT_MAX_PLACES_PER_HOUR"):
        cfg.max_places_per_hour = int(os.getenv("BOT_MAX_PLACES_PER_HOUR", "60"))
    if os.getenv("BOT_ORDER_TIMEOUT_SEC"):
        cfg.order_timeout_sec = float(os.getenv("BOT_ORDER_TIMEOUT_SEC", "15"))
    if os.getenv("BOT_CHASE_TICKS"):
        cfg.chase_ticks = int(os.getenv("BOT_CHASE_TICKS", "0"))
    if os.getenv("RECONCILE_CANCEL_ORPHANS", "").strip().lower() in {"1", "true", "yes"}:
        cfg.reconcile_cancel_orphans = True
    if os.getenv("BOT_OMS_RESUME", "").strip().lower() in {"1", "true", "yes"}:
        cfg.oms_resume_on_startup = True
    if os.getenv("BOT_OMS_RESUME", "").strip().lower() in {"0", "false", "no"}:
        cfg.oms_resume_on_startup = False
    if os.getenv("BOT_EVENT_DRIVEN_BARS", "").strip().lower() in {"1", "true", "yes"}:
        cfg.event_driven_bars = True
    if os.getenv("BOT_USE_EXCHANGE_TP_SL", "").strip().lower() in {"1", "true", "yes"}:
        cfg.use_exchange_tp_sl = True
    if os.getenv("BOT_USE_EXCHANGE_TP_SL", "").strip().lower() in {"0", "false", "no"}:
        cfg.use_exchange_tp_sl = False
    if os.getenv("BOT_WAIT_FOR_SESSION", "").strip().lower() in {"1", "true", "yes"}:
        cfg.wait_for_session = True
    if os.getenv("BOT_WAIT_FOR_SESSION", "").strip().lower() in {"0", "false", "no"}:
        cfg.wait_for_session = False
    if os.getenv("BOT_INCLUDE_NIGHT_SESSION", "").strip().lower() in {"0", "false", "no"}:
        cfg.include_night_session = False
    if os.getenv("BOT_INCLUDE_NIGHT_SESSION", "").strip().lower() in {"1", "true", "yes"}:
        cfg.include_night_session = True
    if os.getenv("BOT_SESSION_POLL_CLOSED_SEC"):
        cfg.session_poll_closed_sec = float(os.getenv("BOT_SESSION_POLL_CLOSED_SEC", "180"))
    if os.getenv("BOT_SESSION_POLL_WEEKEND_SEC"):
        cfg.session_poll_weekend_sec = float(os.getenv("BOT_SESSION_POLL_WEEKEND_SEC", "900"))
    if os.getenv("BOT_OHLC_WS_BUFFER", "").strip().lower() in {"1", "true", "yes"}:
        cfg.ohlc_ws_buffer = True
    if os.getenv("BOT_OHLC_WS_BUFFER", "").strip().lower() in {"0", "false", "no"}:
        cfg.ohlc_ws_buffer = False
    if os.getenv("BOT_OHLC_PERSIST", "").strip().lower() in {"1", "true", "yes"}:
        cfg.ohlc_persist = True
    if os.getenv("BOT_OHLC_PERSIST", "").strip().lower() in {"0", "false", "no"}:
        cfg.ohlc_persist = False
    if os.getenv("BOT_OHLC_REST_RECONCILE_SEC"):
        cfg.ohlc_rest_reconcile_sec = float(os.getenv("BOT_OHLC_REST_RECONCILE_SEC", "600"))
    if os.getenv("BOT_GATE_FAIL_CLOSED", "").strip().lower() in {"1", "true", "yes"}:
        cfg.gate_fail_closed = True
    if os.getenv("BOT_GATE_FAIL_CLOSED", "").strip().lower() in {"0", "false", "no"}:
        cfg.gate_fail_closed = False
    if os.getenv("BOT_RECONCILE_FAIL_THRESHOLD"):
        cfg.reconcile_fail_threshold = int(os.getenv("BOT_RECONCILE_FAIL_THRESHOLD", "5"))
    if os.getenv("BOT_RECONCILE_PAUSE_SEC"):
        cfg.reconcile_pause_sec = float(os.getenv("BOT_RECONCILE_PAUSE_SEC", "120"))
    if os.getenv("BOT_ARM_WHEN_FUNDED", "").strip().lower() in {"0", "false", "no"}:
        cfg.arm_when_funded = False
    if os.getenv("BOT_ARM_WHEN_FUNDED", "").strip().lower() in {"1", "true", "yes"}:
        cfg.arm_when_funded = True
    if os.getenv("BOT_DYNAMIC_SIZE_TO_QMAX", "").strip().lower() in {"1", "true", "yes"}:
        cfg.dynamic_size_to_qmax = True
    if os.getenv("BOT_DYNAMIC_SIZE_TO_QMAX", "").strip().lower() in {"0", "false", "no"}:
        cfg.dynamic_size_to_qmax = False
    if os.getenv("BOT_STRICT_CONFIG", "").strip().lower() in {"1", "true", "yes"}:
        cfg.strict_config = True
    if os.getenv("BOT_STRICT_CONFIG", "").strip().lower() in {"0", "false", "no"}:
        cfg.strict_config = False
    if os.getenv("ALERTS_ENABLED", "").strip().lower() in {"0", "false", "no"}:
        cfg.alerts["enabled"] = False
    if os.getenv("ALERTS_MIN_LEVEL"):
        cfg.alerts["min_level"] = os.getenv("ALERTS_MIN_LEVEL", "warning").strip().lower()
    if os.getenv("TELEGRAM_BOT_TOKEN"):
        cfg.alerts.setdefault("telegram", {})
        cfg.alerts["telegram"]["bot_token"] = os.getenv("TELEGRAM_BOT_TOKEN")
    if os.getenv("TELEGRAM_CHAT_ID"):
        cfg.alerts.setdefault("telegram", {})
        cfg.alerts["telegram"]["chat_id"] = os.getenv("TELEGRAM_CHAT_ID")
    if os.getenv("DISCORD_WEBHOOK_URL"):
        cfg.alerts["discord_webhook"] = os.getenv("DISCORD_WEBHOOK_URL")
    return cfg


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


BotConfig = EngineConfig
