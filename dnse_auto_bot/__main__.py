#!/usr/bin/env python3
"""python -m dnse_auto_bot [paper|live|smoke|forever]"""
from __future__ import annotations

import sys
from pathlib import Path

# Allow running as module from repo root
_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from dnse_auto_bot.examples.derivative_auto_trade_bot import main

if __name__ == "__main__":
    raise SystemExit(main())
