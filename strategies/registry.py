"""策略与插件集中注册表（strategies.registry）。

提供：
  - list_strategies(market=None) / get_strategy(strategy_id)
  - list_plugins(market=None)
  - default_params_for_strategy(market, strategy_id, universe=None)
  - build_engine_bundle(market, strategy_id, params, plugins, ...)
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

import config
from core.engine.params import cn_board_defaults, us_live_defaults
from core.cn_market import get_board_config
from core.engine.market_rules import CNMarketRules, USMarketRules
from core.engine.plugins import (
    CNLayeredExitPlugin,
    CNNWavePlugin,
    CNRegimePlugin,
    CNRotationPlugin,
    CNRsMomentumPlugin,
    DynamicFactorPlugin,
    EngineBundle,
    PanicBulletPlugin,
    RSMomentumPlugin,
    StrategyPlugin,
    USLayeredExitPlugin,
    USMssRegimePlugin,
    USSimpleEMAExitPlugin,
)

_STRATEGY_REGISTRY: dict[str, StrategyPlugin] = {}


def register_strategy(plugin: StrategyPlugin) -> None:
    _STRATEGY_REGISTRY[plugin.id] = plugin


def _init_builtin_strategies() -> None:
    if _STRATEGY_REGISTRY:
        return
    register_strategy(RSMomentumPlugin())
    register_strategy(DynamicFactorPlugin())
    register_strategy(CNRsMomentumPlugin())
    register_strategy(CNRotationPlugin())
    register_strategy(CNNWavePlugin())


def get_strategy(strategy_id: str) -> StrategyPlugin:
    _init_builtin_strategies()
    sid = str(strategy_id or '').strip()
    if sid not in _STRATEGY_REGISTRY:
        raise ValueError(f'未知策略: {strategy_id}，可选: {", ".join(_STRATEGY_REGISTRY)}')
    return _STRATEGY_REGISTRY[sid]


def list_strategies(market: str | None = None, *, include_backtest_only: bool = False) -> list[dict[str, Any]]:
    _init_builtin_strategies()
    out: list[dict[str, Any]] = []
    for plugin in _STRATEGY_REGISTRY.values():
        if market and plugin.market != market:
            continue
        if not include_backtest_only and plugin.id == 'dynamic_factor':
            continue
        out.append({
            'id': plugin.id,
            'name': plugin.name,
            'market': plugin.market,
            'description': plugin.description,
            'default_params': dict(plugin.default_params),
            'param_schema': list(plugin.param_schema),
        })
    return out


def list_plugins(market: str | None = None) -> list[dict[str, Any]]:
    """返回实验室与回测可插拔组件元数据清单。"""
    plugins = [
        {
            'id': 'panic_bullet',
            'market': 'us',
            'category': 'reserve',
            'name': '恐慌子弹池（10% SPY）',
            'description': '独立记账预留总净值 10% 资金；当 VIX >= 35 且 SPY 距 252 日高点回撤 >= 15% 时分 3 批（间隔 >= 5 交易日）买入 SPY；VIX < 20 或满 120 交易日清仓退出。',
            'default_config': {
                'enabled': False,
                'reserve_pct': 0.10,
                'vix_entry': 35.0,
                'spy_dd_entry': -0.15,
                'tranches': 3,
                'min_interval_days': 5,
                'vix_exit': 20.0,
                'max_hold_days': 120,
                'target_symbol': 'SPY',
            },
        },
        {
            'id': 'us_exit_mode',
            'market': 'us',
            'category': 'exit',
            'name': '出场止损模式',
            'description': 'legacy=ATR自适应+分级移动止盈+时间/背离/RS衰退；simple=-15%硬止损+EMA21两日破位。',
            'options': [
                {'value': 'legacy', 'label': '多层风控止损（默认）'},
                {'value': 'simple', 'label': '精简 EMA21 止损'},
            ],
            'default_config': {'mode': 'legacy'},
        },
        {
            'id': 'cn_regime',
            'market': 'cn',
            'category': 'regime',
            'name': 'A股大盘温度风控模式',
            'description': '严格避险（weak=0仓）/ 受控轻仓（非熔断 weak 最多 1 槽且限 RS 前 10%，急跌熔断 0 仓）/ 弱市轻仓（weak 最多 1 槽且限 RS 前 5%）/ 关闭风控。',
            'options': [
                {'value': 'strict_zero', 'label': '严格避险（弱市空仓）'},
                {'value': 'guarded_bear', 'label': '受控轻仓（1槽 Top10% · 熔断0仓）'},
                {'value': 'light_bear', 'label': '弱市轻仓（最多1槽 · RS前5%）'},
                {'value': 'off', 'label': '关闭大盘风控'},
            ],
            'default_config': {'bear_mode': 'strict_zero', 'force_flat_in_bear': False},
        },
    ]
    if market:
        return [p for p in plugins if p['market'] == market]
    return plugins


def snapshot_us_default_params(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取当前全局美股风控与策略参数，生成可冻结的组合参数快照（单一真相源派生）。"""
    base = us_live_defaults()
    try:
        from strategies.factors.registry import get_factor_params_from_db
        rp = get_factor_params_from_db('rs_score')
        base['rs_period'] = int(rp.get('period', base['rs_period']))
        base['rs_weights'] = str(rp.get('weights', '') or '')
    except Exception:
        pass

    if overrides:
        for k, v in overrides.items():
            if v is not None:
                base[k] = v
    return base


def snapshot_cn_default_params(board: str = 'main', overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取 A 股对应板块的默认参数快照（单一真相源派生）。"""
    base = cn_board_defaults(board)
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                base[k] = v
    return base


def default_params_for_strategy(market: str, strategy_id: str, universe: str | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    if market == 'us':
        return snapshot_us_default_params(overrides)
    if market == 'cn':
        strat = get_strategy(strategy_id)
        merged_overrides: dict[str, Any] = dict(strat.default_params or {})
        if overrides:
            for k, v in overrides.items():
                if v is not None:
                    merged_overrides[k] = v
        return snapshot_cn_default_params(universe or 'main', merged_overrides)
    raise ValueError(f'未知市场: {market}')


def build_engine_bundle(
    market: str,
    strategy_id: str,
    *,
    universe: str = 'sp500+ndx',
    params: dict[str, Any] | None = None,
    plugins: dict[str, Any] | None = None,
    names: dict[str, str] | None = None,
) -> EngineBundle:
    """根据市场、策略 ID 与插件配置组装完整 EngineBundle。"""
    strat = get_strategy(strategy_id)
    if strat.market != market:
        raise ValueError(f'策略 {strategy_id} 属于市场 {strat.market}，不能用于 {market}')

    plug_cfg = dict(plugins or {})
    merged_params = dict(params or {})

    if market == 'us':
        exit_mode = str(
            (plug_cfg.get('us_exit_mode') or {}).get('mode')
            or merged_params.get('exit_mode')
            or 'legacy'
        )
        exit_plugin = USSimpleEMAExitPlugin() if exit_mode == 'simple' else USLayeredExitPlugin()

        bullet_cfg = plug_cfg.get('panic_bullet') or {}
        reserve_plugin = None
        if bool(bullet_cfg.get('enabled', False)):
            target_sym = str(bullet_cfg.get('target_symbol') or 'SPY').upper()
            reserve_plugin = PanicBulletPlugin(target_symbol=target_sym)
            merged_params['bullet_params'] = dict(bullet_cfg)

        return EngineBundle(
            market='us',
            strategy=strat,
            regime=USMssRegimePlugin(),
            exit_plugin=exit_plugin,
            rules=USMarketRules(),
            reserve=reserve_plugin,
            params=merged_params,
        )

    if market == 'cn':
        cn_reg_cfg = plug_cfg.get('cn_regime') or {}
        if 'bear_mode' in cn_reg_cfg:
            merged_params['bear_mode'] = cn_reg_cfg['bear_mode']
        if 'force_flat_in_bear' in cn_reg_cfg:
            merged_params['force_flat_in_bear'] = bool(cn_reg_cfg['force_flat_in_bear'])
        if 'light_bear_rs_pct' in cn_reg_cfg:
            merged_params['light_bear_rs_pct'] = float(cn_reg_cfg['light_bear_rs_pct'])
        if 'guarded_bear_rs_pct' in cn_reg_cfg:
            merged_params['guarded_bear_rs_pct'] = float(cn_reg_cfg['guarded_bear_rs_pct'])

        rules = CNMarketRules(
            board=universe,
            comm_rate=float(merged_params.get('comm_rate', 0.00025)),
            min_comm=float(merged_params.get('min_comm', 5.0)),
            stamp_tax=float(merged_params.get('stamp_tax', 0.0005)),
            names=names,
        )
        exit_plugin = CNLayeredExitPlugin(
            check_trailing_and_time=(strategy_id in ('cn_rs_momentum', 'cn_n_wave'))
        )
        return EngineBundle(
            market='cn',
            strategy=strat,
            regime=CNRegimePlugin(),
            exit_plugin=exit_plugin,
            rules=rules,
            reserve=None,
            params=merged_params,
        )

    raise ValueError(f'未知市场: {market}')
