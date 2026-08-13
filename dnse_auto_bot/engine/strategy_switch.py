#!/usr/bin/env python3
"""Apply a strategy change only when the book is flat (no positions / OMS open)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from dnse_auto_bot.engine.registry import create as create_strategy

logger = logging.getLogger(__name__)


@dataclass
class SwitchResult:
    ok: bool
    applied: bool
    queued: bool
    reason: str
    name: str
    params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "applied": self.applied,
            "queued": self.queued,
            "reason": self.reason,
            "name": self.name,
            "params": self.params,
        }


def is_flat(bot: Any) -> bool:
    n_brackets = len(getattr(bot.position_risk, "brackets", {}) or {})
    n_paper = len(getattr(bot.paper, "positions", {}) or {})
    n_oms = 0
    try:
        n_oms = len(bot.oms.open_intents())
    except Exception:
        n_oms = int((bot.oms.stats() or {}).get("open") or 0)
    return n_brackets == 0 and n_paper == 0 and n_oms == 0


def switch_strategy(bot: Any, name: str, params: Optional[Dict[str, Any]] = None) -> SwitchResult:
    key = str(name or "").strip().lower()
    params = dict(params or {})
    if not key:
        return SwitchResult(False, False, False, "empty_name", name=key, params=params)
    try:
        create_strategy(key, params)
    except KeyError:
        return SwitchResult(False, False, False, "unknown_strategy", name=key, params=params)
    except Exception as exc:
        return SwitchResult(False, False, False, f"invalid_params:{exc}", name=key, params=params)

    if not is_flat(bot):
        bot._pending_switch = {"name": key, "params": params}
        bot.events.emit("strategy_switch_queued", name=key)
        return SwitchResult(True, False, True, "queued", name=key, params=params)
    return apply_strategy(bot, key, params)


def apply_strategy(bot: Any, name: str, params: Optional[Dict[str, Any]] = None) -> SwitchResult:
    key = str(name).strip().lower()
    params = dict(params or {})
    try:
        strat = create_strategy(key, params)
    except Exception as exc:
        return SwitchResult(False, False, False, f"create_failed:{exc}", name=key, params=params)
    prev = getattr(bot.strategy, "name", type(bot.strategy).__name__)
    try:
        bot.strategy.on_stop()
    except Exception:
        pass
    bot.strategy = strat
    bot._strategies["__default__"] = strat
    bot._strategies.pop(key, None)
    bot.config.strategy.name = key
    bot.config.strategy.params = params
    bot._strategy_name = key
    try:
        strat.on_start()
    except Exception as exc:
        bot.events.emit("strategy_on_start_error", error=str(exc), name=key)
    bot._pending_switch = None
    bot.events.emit("strategy_switched", previous=prev, name=key)
    bot.alerts.emit("strategy_switched", level="info", previous=prev, name=key)
    return SwitchResult(True, True, False, "applied", name=key, params=params)


def maybe_apply_queued(bot: Any) -> Optional[SwitchResult]:
    pending = getattr(bot, "_pending_switch", None)
    if not pending:
        return None
    if not is_flat(bot):
        return None
    return apply_strategy(bot, pending.get("name") or "", pending.get("params") or {})


def process_switch_file(bot: Any, path: Optional[Path] = None) -> Optional[SwitchResult]:
    file_path = Path(path) if path is not None else (bot.runtime / "SWITCH")
    if not file_path.exists():
        return None
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(raw, str):
            name, params = raw, {}
        else:
            name = str((raw or {}).get("name") or "")
            params = dict((raw or {}).get("params") or {})
        return switch_strategy(bot, name, params)
    except Exception as exc:
        bot.events.emit("switch_file_error", error=str(exc))
        return SwitchResult(False, False, False, f"switch_file_error:{exc}", name="")
    finally:
        try:
            file_path.unlink()
        except OSError:
            pass
