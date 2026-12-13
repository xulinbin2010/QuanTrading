"""统一日线组合推进引擎与可插拔策略架构（core.engine）。

美股与 A 股的回测、Walk-Forward 与策略实验室共享本引擎，
彻底消除双份撮合逻辑与前瞻偏差隐患。
"""
from .types import (
    BulletState,
    DailySnapshot,
    EngineRunResult,
    MarketContext,
    OrderIntent,
    PortfolioState,
    PositionState,
    RegimeDecision,
    TradeFill,
)
from .market_rules import CNMarketRules, MarketRuleSet, USMarketRules, calc_us_commission
from .plugins import (
    CNLayeredExitPlugin,
    CNRegimePlugin,
    CNRotationPlugin,
    CNRsMomentumPlugin,
    DynamicFactorPlugin,
    EngineBundle,
    ExitPlugin,
    PanicBulletPlugin,
    RegimePlugin,
    ReservePlugin,
    RSMomentumPlugin,
    StrategyPlugin,
    USLayeredExitPlugin,
    USMssRegimePlugin,
    USSimpleEMAExitPlugin,
)
from .runner import DailyPortfolioEngine, build_cn_context, build_us_context

__all__ = [
    'BulletState',
    'CNLayeredExitPlugin',
    'CNMarketRules',
    'CNRegimePlugin',
    'CNRotationPlugin',
    'CNRsMomentumPlugin',
    'DailyPortfolioEngine',
    'DailySnapshot',
    'DynamicFactorPlugin',
    'EngineBundle',
    'EngineRunResult',
    'ExitPlugin',
    'MarketContext',
    'MarketRuleSet',
    'OrderIntent',
    'PanicBulletPlugin',
    'PortfolioState',
    'PositionState',
    'RegimeDecision',
    'RegimePlugin',
    'ReservePlugin',
    'RSMomentumPlugin',
    'StrategyPlugin',
    'TradeFill',
    'USLayeredExitPlugin',
    'USMarketRules',
    'USMssRegimePlugin',
    'USSimpleEMAExitPlugin',
    'build_cn_context',
    'build_us_context',
    'calc_us_commission',
]
