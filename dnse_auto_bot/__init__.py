"""
DNSE Auto Bot — derivative auto-trading package for DNSE OpenAPI.

Layers
------
- ``dnse_auto_bot.sdk``     — API client / order utils / trading facade (upgrade independently)
- ``dnse_auto_bot.engine``   — config, registry, bot, paper/backtest, execution pipeline
- ``dnse_auto_bot.strategies`` — registered strategy factories

>>> from dnse_auto_bot import DNSEClientV2, DerivativeTrading, DerivativeAutoBot, load_config
>>> bot = DerivativeAutoBot(load_config())
"""
from __future__ import annotations

from .engine import (
    BacktestResult,
    BotConfig,
    DerivativeAutoBot,
    EngineConfig,
    ExecutionPipeline,
    OrderIntent,
    PaperBroker,
    PositionRiskEngine,
    StrategySpec,
    SymbolSpec,
    available as available_strategies,
    create as create_strategy,
    load_config,
    register,
    register_class,
    run_backtest,
)
from .risk import PortfolioRiskConfig, PortfolioRiskManager, RiskDecision, RiskProfile
from .runtime_helpers import (
    BotStateStore,
    EventLogger,
    HealthWriter,
    InstanceLock,
    TradeJournal,
)
from .sdk import (
    DERIVATIVE_LOT_SIZE,
    DERIVATIVE_TICK_SIZE,
    DNSEAPIError,
    DNSEClientV2,
    DerivativeOrderLimits,
    DerivativeTrading,
    OrderLimits,
    OrderRiskConfig,
    OrderValidationError,
    ResolvedSymbol,
    RiskConfig,
    normalize_derivative_order_price,
    normalize_stock_order_price,
    normalize_stock_order_quantity,
    read_email_otp,
    stock_tick_size_vnd,
    to_vnd_price,
)
from .strategy import (
    ACTION_BUY,
    ACTION_CLOSE,
    ACTION_CLOSE_LONG,
    ACTION_CLOSE_SHORT,
    ACTION_HOLD,
    ACTION_SELL,
    EmaStrategy,
    HoldStrategy,
    Strategy,
    StrategyContext,
    TradeSignal,
)

__all__ = [
    # SDK
    "DNSEClientV2",
    "DNSEAPIError",
    "OrderValidationError",
    "OrderLimits",
    "DerivativeOrderLimits",
    "DERIVATIVE_TICK_SIZE",
    "DERIVATIVE_LOT_SIZE",
    "normalize_stock_order_price",
    "normalize_stock_order_quantity",
    "normalize_derivative_order_price",
    "read_email_otp",
    "stock_tick_size_vnd",
    "to_vnd_price",
    "DerivativeTrading",
    "ResolvedSymbol",
    "OrderRiskConfig",
    "RiskConfig",
    # Engine
    "DerivativeAutoBot",
    "EngineConfig",
    "BotConfig",
    "SymbolSpec",
    "StrategySpec",
    "load_config",
    "register",
    "register_class",
    "create_strategy",
    "available_strategies",
    "ExecutionPipeline",
    "OrderIntent",
    "PaperBroker",
    "run_backtest",
    "BacktestResult",
    "PositionRiskEngine",
    # Risk / strategy / runtime
    "PortfolioRiskConfig",
    "PortfolioRiskManager",
    "RiskProfile",
    "RiskDecision",
    "Strategy",
    "StrategyContext",
    "TradeSignal",
    "EmaStrategy",
    "HoldStrategy",
    "ACTION_BUY",
    "ACTION_SELL",
    "ACTION_HOLD",
    "ACTION_CLOSE",
    "ACTION_CLOSE_LONG",
    "ACTION_CLOSE_SHORT",
    "EventLogger",
    "TradeJournal",
    "BotStateStore",
    "HealthWriter",
    "InstanceLock",
]

__version__ = "1.1.0"
