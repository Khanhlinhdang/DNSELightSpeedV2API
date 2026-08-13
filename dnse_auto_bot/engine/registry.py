#!/usr/bin/env python3
"""Strategy registry — register/load strategies by name for easy swapping."""
from __future__ import annotations

import importlib
import logging
import pkgutil
from typing import Any, Callable, Dict, Optional, Type

from dnse_auto_bot.strategy import Strategy

logger = logging.getLogger(__name__)

StrategyFactory = Callable[..., Strategy]

_REGISTRY: Dict[str, StrategyFactory] = {}


def register(name: str, factory: Optional[StrategyFactory] = None):
    """
    Register a strategy factory.

    Usage::

        @register("ema")
        def build(**params):
            return EmaStrategy(**params)

        # or
        register("hold", lambda **kw: HoldStrategy())
    """
    key = str(name).strip().lower()

    def decorator(fn: StrategyFactory) -> StrategyFactory:
        _REGISTRY[key] = fn
        return fn

    if factory is not None:
        _REGISTRY[key] = factory
        return factory
    return decorator


def register_class(name: str, cls: Type[Strategy], **default_params: Any) -> None:
    register(name, lambda **kw: cls(**{**default_params, **kw}))


def get(name: str) -> StrategyFactory:
    key = str(name).strip().lower()
    if key not in _REGISTRY:
        discover_builtin()
    if key not in _REGISTRY:
        raise KeyError(f"Unknown strategy '{name}'. Available: {sorted(_REGISTRY)}")
    return _REGISTRY[key]


def create(name: str, params: Optional[Dict[str, Any]] = None) -> Strategy:
    factory = get(name)
    return factory(**(params or {}))


def available() -> Dict[str, StrategyFactory]:
    discover_builtin()
    return dict(_REGISTRY)


def discover_builtin() -> None:
    """Import / re-register dnse_auto_bot.strategies builtins and plugins."""
    try:
        from dnse_auto_bot import strategies as pkg
    except ImportError:
        return
    register_all = getattr(pkg, "register_builtins", None)
    if callable(register_all):
        try:
            register_all()
        except Exception as exc:
            logger.warning("Failed registering builtin strategies: %s", exc)
    for mod in pkgutil.iter_modules(pkg.__path__, pkg.__name__ + "."):
        short = mod.name.rsplit(".", 1)[-1]
        # Skip private / template packages (e.g. _template, _smc_joshua shim).
        if short.startswith("_"):
            continue
        try:
            importlib.import_module(mod.name)
        except Exception as exc:
            logger.warning("Failed loading strategy module %s: %s", mod.name, exc)


def clear() -> None:
    _REGISTRY.clear()
