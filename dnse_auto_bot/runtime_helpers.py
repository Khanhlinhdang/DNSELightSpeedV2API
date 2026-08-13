#!/usr/bin/env python3
"""Runtime helpers for long-running DNSE derivative bots: logs, state, lock, health."""
from __future__ import annotations

import atexit
import csv
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class EventLogger:
    """Structured JSONL event log + mirrored Python logging."""

    REDACT_KEYS = ("token", "otp", "password", "secret")

    def __init__(self, path: Path, *, also_log: bool = True, max_bytes: int = 20 * 1024 * 1024):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.also_log = also_log
        self.max_bytes = int(max_bytes)
        self._fh = self.path.open("a", encoding="utf-8")

    @classmethod
    def redact(cls, obj: Any) -> Any:
        if isinstance(obj, dict):
            out: Dict[str, Any] = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if any(s in kl for s in cls.REDACT_KEYS):
                    out[k] = "***"
                else:
                    out[k] = cls.redact(v)
            return out
        if isinstance(obj, list):
            return [cls.redact(x) for x in obj]
        return obj

    def _maybe_rotate(self) -> None:
        if self.max_bytes <= 0:
            return
        try:
            self._fh.flush()
            size = self.path.stat().st_size
        except OSError:
            return
        if size < self.max_bytes:
            return
        try:
            self._fh.close()
        except Exception:
            pass
        dest = self.path.with_name(self.path.name + ".1")
        try:
            if dest.exists():
                dest.unlink()
            self.path.replace(dest)
        except OSError as exc:
            logger.warning("event log rotate failed: %s", exc)
        self._fh = self.path.open("a", encoding="utf-8")

    def emit(self, event: str, **payload: Any) -> Dict[str, Any]:
        safe = self.redact(dict(payload))
        row = {"ts": time.time(), "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **safe}
        self._maybe_rotate()
        self._fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        self._fh.flush()
        if self.also_log:
            logger.info("%s %s", event, {k: v for k, v in safe.items() if k not in {"body", "raw"}})
        return row

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


class TradeJournal:
    """Append-only CSV journal for entries / exits / rejects."""

    FIELDS = [
        "ts",
        "event",
        "mode",
        "symbol",
        "contract",
        "side",
        "action",
        "qty",
        "price",
        "order_id",
        "order_status",
        "error",
        "reason",
        "extra",
    ]

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            with self.path.open("w", newline="", encoding="utf-8") as fh:
                csv.DictWriter(fh, fieldnames=self.FIELDS).writeheader()

    def write(self, **row: Any) -> None:
        data = {k: row.get(k, "") for k in self.FIELDS}
        data["ts"] = data["ts"] or time.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(data.get("extra"), (dict, list)):
            data["extra"] = json.dumps(data["extra"], ensure_ascii=False, default=str)
        with self.path.open("a", newline="", encoding="utf-8") as fh:
            csv.DictWriter(fh, fieldnames=self.FIELDS).writerow(data)


CURRENT_STATE_VERSION = 1


def migrate_bot_state(data: Dict[str, Any]) -> Dict[str, Any]:
    """Migrate persisted state.json payloads to CURRENT_STATE_VERSION."""
    out = dict(data or {})
    version = int(out.get("state_version") or 0)
    if version < 1:
        out["state_version"] = 1
        pr = out.get("position_risk")
        if pr is None:
            out["position_risk"] = {}
        elif isinstance(pr, dict) and "brackets" not in pr and pr:
            if all(isinstance(v, dict) and ("side" in v or "entry_price" in v) for v in pr.values()):
                out["position_risk"] = {
                    "brackets": pr,
                    "realized_pnl_points": 0.0,
                    "realized_pnl_vnd": 0.0,
                }
        version = 1
    out["state_version"] = CURRENT_STATE_VERSION
    return out


@dataclass
class BotState:
    state_version: int = CURRENT_STATE_VERSION
    day_key: str = ""
    day_start_secure: float = 0.0
    peak_secure: float = 0.0
    entries_paused: bool = False
    pause_reason: str = ""
    last_bar_time: Optional[int] = None
    executed_keys: List[str] = field(default_factory=list)
    reconnect_count: int = 0
    last_heartbeat: float = 0.0
    position_risk: Dict[str, Any] = field(default_factory=dict)
    places_today: int = 0
    notional_today: float = 0.0
    day_places_key: str = ""
    extras: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BotState":
        raw = migrate_bot_state(dict(data or {}))
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in raw.items() if k in known}
        return cls(**kwargs)


class BotStateStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state = BotState()
        self.load()

    def load(self) -> BotState:
        if self.path.exists():
            try:
                self.state = BotState.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
            except Exception as exc:
                logger.warning("Failed to load state %s: %s", self.path, exc)
                self.state = BotState()
        return self.state

    def save(self) -> None:
        self.state.state_version = CURRENT_STATE_VERSION
        self.state.last_heartbeat = time.time()
        payload = json.dumps(self.state.to_dict(), ensure_ascii=False, indent=2)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.path)

    def remember_execution(self, key: str, *, limit: int = 5000) -> None:
        if key in self.state.executed_keys:
            return
        self.state.executed_keys.append(key)
        if len(self.state.executed_keys) > limit:
            self.state.executed_keys = self.state.executed_keys[-limit:]
        self.save()

    def was_executed(self, key: str) -> bool:
        return key in self.state.executed_keys


class HealthWriter:
    """Write heartbeat health JSON for external monitors."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, payload: Dict[str, Any]) -> None:
        doc = {"ts": time.time(), "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S"), **payload}
        self.path.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


class InstanceLock:
    """Single-instance file lock (Windows + POSIX)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = None

    def acquire(self) -> None:
        self._fh = open(self.path, "a+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                self._fh.write(f"pid={os.getpid()}\n")
                self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fh.seek(0)
                self._fh.truncate()
                self._fh.write(f"pid={os.getpid()}\n")
                self._fh.flush()
        except OSError as exc:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
            raise RuntimeError(f"Another bot instance holds {self.path}") from exc
        atexit.register(self.release)

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
