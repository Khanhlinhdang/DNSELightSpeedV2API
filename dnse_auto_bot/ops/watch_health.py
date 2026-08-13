#!/usr/bin/env python3
"""Watch health.json TTL — exit 2 when heartbeat is stale (cron / Docker HEALTHCHECK)."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def load_health(path: Path) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def is_stale(
    health: Dict[str, Any],
    *,
    now: Optional[float] = None,
    heartbeat_seconds: Optional[float] = None,
    ttl_mult: float = 3.0,
) -> bool:
    ts = float(health.get("ts") or 0)
    hb = float(
        heartbeat_seconds
        if heartbeat_seconds is not None
        else (health.get("heartbeat_seconds") or 30.0)
    )
    ttl = max(1.0, hb) * float(ttl_mult)
    return (now if now is not None else time.time()) - ts > ttl


def check_health(
    path: Path,
    *,
    now: Optional[float] = None,
    heartbeat_seconds: Optional[float] = None,
) -> int:
    """Return 0 if fresh, 2 if missing/stale."""
    p = Path(path)
    if not p.exists():
        return 2
    try:
        health = load_health(p)
    except (OSError, json.JSONDecodeError, ValueError):
        return 2
    if is_stale(health, now=now, heartbeat_seconds=heartbeat_seconds):
        return 2
    return 0


def _maybe_alert_stale(path: Path) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        from dnse_auto_bot.engine.alerts import AlertBus

        bus = AlertBus(
            {
                "enabled": True,
                "min_level": "critical",
                "cooldown_seconds": 0,
                "telegram": {"bot_token": token, "chat_id": chat},
            }
        )
        bus.emit("stale_health", level="critical", path=str(path))
        time.sleep(0.4)
    except Exception:
        pass


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    default = Path(__file__).resolve().parents[1] / "runtime" / "health.json"
    path = Path(args[0]) if args else Path(os.getenv("BOT_HEALTH", str(default)))
    code = check_health(path)
    if code != 0:
        _maybe_alert_stale(path)
        print(f"stale_health path={path}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
