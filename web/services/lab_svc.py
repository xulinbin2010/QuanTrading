"""策略实验室统一服务层（Lab Service，零券商依赖）。

统一管理美股与 A 股的多组合并行实验、参数冻结、热启动重放、
按交易日增量步进、下日候选信号预览、主组合切换与风险监控联动。
"""
from __future__ import annotations

import argparse
import copy
import logging
import math
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.cn_data_store import AStockDataStore
from core.cn_market import VALID_CN_BOARDS, get_board_config
from core.cn_regime import latest_cn_regime_snapshot
from core.data_store import DataStore
from core.universe import US_CORE_UNIVERSE, US_CORE_UNIVERSE_LABEL, normalize_us_universe
from core.engine import (
    BulletState,
    DailyPortfolioEngine,
    MarketContext,
    PortfolioState,
    PositionState,
    build_cn_context,
    build_us_context,
)
from core.lab_db import LabDatabase
from core.market_regime import compute_mss, mss_label
from strategies.registry import (
    build_engine_bundle,
    default_params_for_strategy,
    get_strategy,
    list_plugins,
    list_strategies,
)

_logger = logging.getLogger(__name__)
_STEP_LOCK = threading.Lock()
_RUN_STATE: dict[str, Any] = {'running': False, 'last_error': None}
_CACHE_LOCK = threading.Lock()
_DETAIL_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 120.0


def invalidate_cache() -> None:
    """清理策略实验室摘要/预览缓存（推进/新建/归档/数据补齐后调用）。"""
    with _CACHE_LOCK:
        _DETAIL_CACHE.clear()


def get_run_status() -> dict[str, Any]:
    return dict(_RUN_STATE)


def _clean_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _latest_market_date_for(market: str, universe: str) -> str | None:
    """读取本地基准最新已收盘交易日（纯读本地 Parquet）。"""
    dl_start = (date.today() - timedelta(days=30)).strftime('%Y-%m-%d')
    dl_end = date.today().strftime('%Y-%m-%d')
    if market == 'us':
        df = DataStore().get(['SPY'], start=dl_start, end=dl_end, min_rows=1, auto_update=False).get('SPY')
    else:
        bcfg = get_board_config(universe)
        df = AStockDataStore().get_index(bcfg['benchmark'], start=dl_start, end=dl_end, auto_update=False)
    if df is not None and not df.empty:
        return str(pd.Timestamp(df.index[-1]).date())
    return None


def _next_day_str(date_str: str) -> str:
    return (pd.Timestamp(date_str) + timedelta(days=1)).strftime('%Y-%m-%d')


def _load_state_from_db(db: LabDatabase, portfolio: dict[str, Any]) -> PortfolioState:
    pid = int(portfolio['id'])
    pos_rows = db.get_positions(pid)
    positions: dict[tuple[str, str], PositionState] = {}
    for p in pos_rows:
        sym = str(p['symbol'])
        sleeve = str(p.get('sleeve') or 'main')
        positions[(sym, sleeve)] = PositionState(
            symbol=sym,
            sleeve=sleeve,
            name=str(p.get('name') or sym),
            shares=int(p['shares']),
            avg_cost=float(p['avg_cost']),
            buy_commission=float(p.get('buy_commission') or 0.0),
            entry_date=str(p['entry_date']),
            peak_price=float(p['peak_price']),
            last_close=float(p.get('last_close') or p['avg_cost']),
            atr_at_entry=float(p['atr_at_entry']) if p.get('atr_at_entry') is not None else None,
            pool_name=p.get('pool_name'),
            sector=p.get('sector'),
            industry=p.get('industry'),
            pending_exit_reason=p.get('pending_exit_reason'),
        )

    plugins = portfolio.get('plugins') or {}
    bullet_cfg = plugins.get('panic_bullet') or {}
    bullet_enabled = portfolio['market'] == 'us' and bool(bullet_cfg.get('enabled', False))
    reserve_pct = float(bullet_cfg.get('reserve_pct', 0.10))
    bullet = BulletState.from_dict(
        portfolio.get('bullet_state'),
        enabled=bullet_enabled,
        reserve_pct=reserve_pct,
        cash=float(portfolio.get('bullet_cash') or 0.0),
    )

    stats = db.get_closed_stats(pid)
    main_realized = float(stats['realized_pnl']) - float(stats['bullet_realized_pnl'])
    if bullet.realized_pnl == 0.0 and float(stats['bullet_realized_pnl']) != 0.0:
        bullet.realized_pnl = float(stats['bullet_realized_pnl'])

    return PortfolioState(
        cash=float(portfolio['cash']),
        positions=positions,
        bullet=bullet,
        eval_day_counter=int(portfolio.get('eval_day_counter') or 0),
        realized_pnl=main_realized,
    )


def _compute_metrics(portfolio: dict[str, Any], snapshots: list[dict[str, Any]], closed_stats: dict[str, Any]) -> dict[str, Any]:
    initial_cash = float(portfolio['initial_cash'])
    if not snapshots:
        bullet_cfg = (portfolio.get('plugins') or {}).get('panic_bullet') or {}
        b_enabled = portfolio['market'] == 'us' and bool(bullet_cfg.get('enabled', False))
        return {
            'initial_cash': initial_cash,
            'net_liquidation': initial_cash,
            'cash': float(portfolio['cash']),
            'market_value': 0.0,
            'bullet_cash': float(portfolio.get('bullet_cash') or 0.0),
            'bullet_market_value': 0.0,
            'bullet_enabled': b_enabled,
            'unrealized_pnl': 0.0,
            'realized_pnl': 0.0,
            'bullet_realized_pnl': 0.0,
            'total_return': 0.0,
            'forward_return': None,
            'warmup_return': None,
            'has_warmup': False,
            'annual_return': 0.0,
            'bench_return': 0.0,
            'excess_return': 0.0,
            'max_drawdown': 0.0,
            'sharpe': 0.0,
            'win_rate': closed_stats['win_rate'],
            'total_closed': closed_stats['total_closed'],
            'positions_count': 0,
            'regime_state': None,
        }

    latest = snapshots[-1]
    net_liq = float(latest['net_liquidation'])
    total_ret = (net_liq - initial_cash) / initial_cash if initial_cash > 0 else 0.0

    warmup_snaps = [s for s in snapshots if s.get('is_warmup')]
    forward_snaps = [s for s in snapshots if not s.get('is_warmup')]
    has_warmup = len(warmup_snaps) > 0
    warmup_ret = (
        (float(warmup_snaps[-1]['net_liquidation']) - initial_cash) / initial_cash
        if (has_warmup and initial_cash > 0)
        else None
    )
    forward_base = float(warmup_snaps[-1]['net_liquidation']) if has_warmup else initial_cash
    forward_ret = (
        (float(forward_snaps[-1]['net_liquidation']) - forward_base) / forward_base
        if (forward_snaps and forward_base > 0)
        else None
    )

    eq_s = pd.Series([float(s['net_liquidation']) for s in snapshots], dtype=float)
    roll_max = eq_s.cummax()
    max_dd = float(((eq_s - roll_max) / roll_max).min()) if len(eq_s) > 0 else 0.0
    rets = eq_s.pct_change().dropna()
    sharpe = float(np.sqrt(252.0) * rets.mean() / rets.std()) if (len(rets) > 1 and rets.std() > 0) else 0.0
    n_days = max(len(snapshots), 1)
    ann_ret = (1.0 + total_ret) ** (252.0 / n_days) - 1.0 if total_ret > -1.0 else -1.0

    bench_vals = [s.get('bench_close') for s in snapshots if s.get('bench_close') is not None]
    bench_ret = (float(bench_vals[-1]) / float(bench_vals[0]) - 1.0) if (len(bench_vals) >= 2 and float(bench_vals[0]) > 0) else 0.0

    bullet_cfg = (portfolio.get('plugins') or {}).get('panic_bullet') or {}
    b_enabled = portfolio['market'] == 'us' and bool(bullet_cfg.get('enabled', False))

    return {
        'initial_cash': round(initial_cash, 2),
        'net_liquidation': round(net_liq, 2),
        'cash': round(float(latest['cash']), 2),
        'market_value': round(float(latest['market_value']), 2),
        'bullet_cash': round(float(latest.get('bullet_cash') or 0.0), 2),
        'bullet_market_value': round(float(latest.get('bullet_market_value') or 0.0), 2),
        'bullet_enabled': b_enabled,
        'unrealized_pnl': round(float(latest['unrealized_pnl']), 2),
        'realized_pnl': round(float(latest['realized_pnl']), 2),
        'bullet_realized_pnl': round(float(latest.get('bullet_realized_pnl') or 0.0), 2),
        'total_return': round(total_ret, 6),
        'forward_return': round(forward_ret, 6) if forward_ret is not None else None,
        'warmup_return': round(warmup_ret, 6) if warmup_ret is not None else None,
        'has_warmup': has_warmup,
        'annual_return': round(ann_ret, 6),
        'bench_return': round(bench_ret, 6),
        'excess_return': round(total_ret - bench_ret, 6),
        'max_drawdown': round(max_dd, 6),
        'sharpe': round(sharpe, 4),
        'win_rate': closed_stats['win_rate'],
        'total_closed': closed_stats['total_closed'],
        'positions_count': int(latest.get('positions_count') or 0),
        'regime_state': latest.get('regime_state'),
    }


def _build_context_for_group(
    market: str,
    universe: str,
    start_date: str,
    held_symbols: list[str],
    *,
    needs_ema21: bool = False,
    breadth_override_pct: float | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
    auto_update: bool = False,
) -> MarketContext:
    if market == 'us':
        return build_us_context(
            universe=universe,
            start_date=start_date,
            held_symbols=held_symbols,
            auto_update=auto_update,
            preloaded_data=preloaded_data,
            preloaded_info=preloaded_info,
            compute_ema21=needs_ema21,
        )
    if market == 'cn':
        return build_cn_context(
            board=universe,
            start_date=start_date,
            held_symbols=held_symbols,
            filter_stale_tradable=True,
            breadth_override_pct=breadth_override_pct,
            preloaded_data=preloaded_data,
            preloaded_bench=preloaded_bench,
            preloaded_names=preloaded_names,
        )
    raise ValueError(f'未知市场: {market}')


def _step_single_portfolio(
    db: LabDatabase,
    portfolio: dict[str, Any],
    ctx: MarketContext,
    engine: DailyPortfolioEngine,
) -> dict[str, Any]:
    pid = int(portfolio['id'])
    state = _load_state_from_db(db, portfolio)
    bundle = build_engine_bundle(
        portfolio['market'],
        portfolio['strategy_id'],
        universe=portfolio['universe'],
        params=portfolio['params'],
        plugins=portfolio['plugins'],
        names=ctx.names,
    )

    all_dates = ctx.all_dates
    last_run = portfolio.get('last_run_date')
    start_ts = pd.Timestamp(portfolio['start_date'])
    if last_run:
        target_dates = [d for d in all_dates if d > pd.Timestamp(last_run)]
    else:
        target_dates = [d for d in all_dates if d >= start_ts]

    if not target_dates:
        return {
            'portfolio_id': pid,
            'name': portfolio['name'],
            'advanced_days': 0,
            'trades_executed': 0,
            'last_run_date': last_run,
            'latest_market_date': str(all_dates[-1].date()),
        }

    # 首次推进且启用恐慌子弹时，将初始资金先按 10% 拆出子弹池（确保第一天主策略不超用子弹钱）
    is_fresh_with_bullet = (
        last_run is None
        and state.bullet.enabled
        and state.bullet.cash <= 0
        and not state.positions
        and state.bullet.tranches_used == 0
    )
    results, _ = engine.run_range(
        target_dates,
        state,
        ctx,
        bundle,
        record_holdings=False,
        initial_rebalance=is_fresh_with_bullet,
    )

    fills = [f for r in results for f in r.fills]
    snapshots = [r.snapshot for r in results]
    last_date_str = str(target_dates[-1].date())
    db.record_day_outputs(
        pid,
        fills=fills,
        snapshots=snapshots,
        positions=state.positions,
        cash=state.cash,
        bullet_state=state.bullet,
        last_run_date=last_date_str,
        eval_day_counter=state.eval_day_counter,
        forward_start_date=str(portfolio['forward_start_date']),
    )
    return {
        'portfolio_id': pid,
        'name': portfolio['name'],
        'advanced_days': len(target_dates),
        'trades_executed': len(fills),
        'last_run_date': last_date_str,
        'latest_market_date': str(all_dates[-1].date()),
    }


def list_strategies_meta(market: str | None = None) -> dict[str, Any]:
    return {
        'strategies': list_strategies(market=market, include_backtest_only=False),
        'plugins': list_plugins(market=market),
        'us_universes': [
            {'key': US_CORE_UNIVERSE, 'label': f'{US_CORE_UNIVERSE_LABEL}（标普500 + 纳指100 + 自选扩展）'},
        ],
        'cn_boards': [
            {
                'key': b,
                'label': get_board_config(b)['name'],
                'description': get_board_config(b)['description'],
                'defaults': get_board_config(b)['defaults'],
            }
            for b in VALID_CN_BOARDS
        ],
    }


def list_portfolios(
    *,
    market: str | None = None,
    include_archived: bool = True,
    db: LabDatabase | None = None,
) -> list[dict[str, Any]]:
    ldb = db or LabDatabase()
    rows = ldb.list_portfolios(market=market, include_archived=include_archived)
    cards: list[dict[str, Any]] = []
    for p in rows:
        pid = int(p['id'])
        snaps = ldb.get_snapshots(pid, limit=1000)
        stats = ldb.get_closed_stats(pid)
        positions = ldb.get_positions(pid)
        metrics = _compute_metrics(p, snaps, stats)
        strat_meta = get_strategy(p['strategy_id'])
        cards.append({
            'id': pid,
            'name': p['name'],
            'market': p['market'],
            'strategy_id': p['strategy_id'],
            'strategy_name': strat_meta.name,
            'status': p['status'],
            'is_primary': p['is_primary'],
            'universe': p['universe'],
            'universe_label': (
                get_board_config(p['universe'])['name'] if p['market'] == 'cn' else US_CORE_UNIVERSE_LABEL
            ),
            'start_date': p['start_date'],
            'forward_start_date': p['forward_start_date'],
            'last_run_date': p['last_run_date'],
            'plugins': p['plugins'],
            'bullet_state': p['bullet_state'],
            'main_positions_count': sum(1 for x in positions if (x.get('sleeve') or 'main') == 'main'),
            'bullet_positions_count': sum(1 for x in positions if x.get('sleeve') == 'bullet'),
            'metrics': metrics,
            'created_at': p['created_at'],
            'updated_at': p['updated_at'],
        })
    return cards


def create_portfolio(
    *,
    name: str,
    market: str,
    strategy_id: str,
    universe: str,
    initial_cash: float,
    start_date: str | None = None,
    params_override: dict[str, Any] | None = None,
    plugins: dict[str, Any] | None = None,
    is_primary: bool = False,
    db: LabDatabase | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """新建实验组合（支持纯前向起点或历史起始日热启动）。"""
    clean_name = (name or '').strip()
    if not clean_name:
        raise ValueError('组合名称不能为空')
    if market not in ('us', 'cn'):
        raise ValueError(f'未知市场: {market}')
    strat = get_strategy(strategy_id)
    if strat.market != market:
        raise ValueError(f'策略 {strategy_id} 不适用于市场 {market}')
    if initial_cash <= 0:
        raise ValueError('初始资金必须大于 0')

    plug_cfg = copy.deepcopy(plugins or {})
    if market == 'cn':
        get_board_config(universe)  # 校验板块
        # A 股暂不启用恐慌子弹
        plug_cfg.pop('panic_bullet', None)
        if 'cn_regime' not in plug_cfg:
            plug_cfg['cn_regime'] = {'bear_mode': 'strict_zero', 'force_flat_in_bear': False}
    else:
        universe = normalize_us_universe(universe)
        if 'panic_bullet' not in plug_cfg:
            plug_cfg['panic_bullet'] = {'enabled': False, 'reserve_pct': 0.10}
        elif plug_cfg['panic_bullet'].get('enabled'):
            plug_cfg['panic_bullet'].setdefault('reserve_pct', 0.10)
            plug_cfg['panic_bullet'].setdefault('target_symbol', 'SPY')
            target_sym = str(plug_cfg['panic_bullet']['target_symbol']).upper()
            if target_sym.startswith('^') or 'VIX' in target_sym:
                raise ValueError(f'恐慌子弹禁止交易指数/VIX 标的: {target_sym}')
        if 'us_exit_mode' not in plug_cfg:
            plug_cfg['us_exit_mode'] = {'mode': 'legacy'}

    frozen_params = default_params_for_strategy(market, strategy_id, universe=universe, overrides=params_override)

    # 确定起始日与前向边界
    latest_mkt = None
    if preloaded_bench is not None and not preloaded_bench.empty:
        latest_mkt = str(pd.Timestamp(preloaded_bench.index[-1]).date())
    elif preloaded_data is not None and 'SPY' in preloaded_data and not preloaded_data['SPY'].empty:
        latest_mkt = str(pd.Timestamp(preloaded_data['SPY'].index[-1]).date())
    else:
        latest_mkt = _latest_market_date_for(market, universe)

    req_start = (start_date or '').strip()
    if not req_start or (latest_mkt and req_start > latest_mkt):
        # 默认「下一交易日起前向跑」
        eff_start = _next_day_str(latest_mkt) if latest_mkt else date.today().strftime('%Y-%m-%d')
        forward_start = eff_start
        needs_warmup = False
    else:
        eff_start = req_start
        forward_start = _next_day_str(latest_mkt) if latest_mkt else eff_start
        needs_warmup = bool(latest_mkt and eff_start <= latest_mkt)

    bullet_enabled = market == 'us' and bool((plug_cfg.get('panic_bullet') or {}).get('enabled', False))
    reserve_pct = float((plug_cfg.get('panic_bullet') or {}).get('reserve_pct', 0.10))
    init_bullet_cash = round(float(initial_cash) * reserve_pct, 4) if bullet_enabled else 0.0
    init_main_cash = round(float(initial_cash) - init_bullet_cash, 4)
    init_bullet_state = BulletState(
        enabled=bullet_enabled,
        reserve_pct=reserve_pct,
        cash=init_bullet_cash,
    ).to_dict()

    ldb = db or LabDatabase()
    created = ldb.create_portfolio(
        name=clean_name,
        market=market,
        strategy_id=strategy_id,
        universe=universe,
        initial_cash=float(initial_cash),
        cash=init_main_cash,
        bullet_cash=init_bullet_cash,
        bullet_state=init_bullet_state,
        params=frozen_params,
        plugins=plug_cfg,
        start_date=eff_start,
        forward_start_date=forward_start,
        is_primary=is_primary,
        status='running',
    )

    warmup_res = None
    if needs_warmup:
        ctx = _build_context_for_group(
            market=market,
            universe=universe,
            start_date=eff_start,
            held_symbols=[],
            needs_ema21=(market == 'us' and (plug_cfg.get('us_exit_mode') or {}).get('mode') == 'simple'),
            preloaded_data=preloaded_data,
            preloaded_bench=preloaded_bench,
            preloaded_info=preloaded_info,
            preloaded_names=preloaded_names,
            auto_update=False,
        )
        warmup_res = _step_single_portfolio(ldb, created, ctx, DailyPortfolioEngine())
        created = ldb.get_portfolio(int(created['id']))  # type: ignore[assignment]

    invalidate_cache()
    if is_primary:
        try:
            from web.services import risk_svc
            risk_svc.invalidate_cache()
        except Exception:
            pass
    return {'portfolio': created, 'warmup': warmup_res}


def clone_portfolio(
    portfolio_id: int,
    *,
    name: str | None = None,
    start_date: str | None = None,
    initial_cash: float | None = None,
    params_override: dict[str, Any] | None = None,
    plugins_override: dict[str, Any] | None = None,
    db: LabDatabase | None = None,
) -> dict[str, Any]:
    ldb = db or LabDatabase()
    src = ldb.get_portfolio(portfolio_id)
    if src is None:
        raise ValueError(f'组合不存在: {portfolio_id}')
    merged_params = copy.deepcopy(src['params'])
    if params_override:
        merged_params.update({k: v for k, v in params_override.items() if v is not None})
    merged_plugins = copy.deepcopy(src['plugins'])
    if plugins_override:
        for pk, pv in plugins_override.items():
            if isinstance(pv, dict) and isinstance(merged_plugins.get(pk), dict):
                merged_plugins[pk].update(pv)
            else:
                merged_plugins[pk] = pv
    new_name = (name or '').strip() or f"{src['name']} (克隆)"
    return create_portfolio(
        name=new_name,
        market=src['market'],
        strategy_id=src['strategy_id'],
        universe=src['universe'],
        initial_cash=float(initial_cash if initial_cash is not None else src['initial_cash']),
        start_date=start_date,
        params_override=merged_params,
        plugins=merged_plugins,
        is_primary=False,
        db=ldb,
    )


def update_status(portfolio_id: int, status: str, *, db: LabDatabase | None = None) -> dict[str, Any]:
    ldb = db or LabDatabase()
    res = ldb.update_status(portfolio_id, status)
    invalidate_cache()
    return res


def set_primary(portfolio_id: int, *, db: LabDatabase | None = None) -> dict[str, Any]:
    ldb = db or LabDatabase()
    res = ldb.set_primary(portfolio_id)
    invalidate_cache()
    try:
        from web.services import risk_svc
        risk_svc.invalidate_cache()
    except Exception:
        pass
    return res


def delete_portfolio(portfolio_id: int, *, db: LabDatabase | None = None) -> None:
    ldb = db or LabDatabase()
    ldb.delete_portfolio(portfolio_id)
    invalidate_cache()


def step_portfolio(
    portfolio_id: int,
    *,
    auto_update: bool = False,
    db: LabDatabase | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """手动推进单个实验组合至本地最新交易日。"""
    del auto_update
    if not _STEP_LOCK.acquire(blocking=False):
        raise RuntimeError('策略实验室正在执行推进，请稍后再试')
    try:
        _RUN_STATE['running'] = True
        _RUN_STATE['last_error'] = None
        try:
            ldb = db or LabDatabase()
            p = ldb.get_portfolio(portfolio_id)
            if p is None:
                raise ValueError(f'组合不存在: {portfolio_id}')
            if p['status'] != 'running':
                raise ValueError(f"组合状态为 {p['status']}，仅运行中（running）的组合可推进")
            held = [x['symbol'] for x in ldb.get_positions(portfolio_id)]
            earliest = p['last_run_date'] or p['start_date']
            needs_ema21 = p['market'] == 'us' and ((p.get('plugins') or {}).get('us_exit_mode') or {}).get('mode') == 'simple'
            ctx = _build_context_for_group(
                market=p['market'],
                universe=p['universe'],
                start_date=earliest,
                held_symbols=held,
                needs_ema21=needs_ema21,
                preloaded_data=preloaded_data,
                preloaded_bench=preloaded_bench,
                preloaded_info=preloaded_info,
                preloaded_names=preloaded_names,
                auto_update=False,
            )
            res = _step_single_portfolio(ldb, p, ctx, DailyPortfolioEngine())
            invalidate_cache()
            return res
        except Exception as exc:
            _RUN_STATE['last_error'] = str(exc)
            raise
        finally:
            _RUN_STATE['running'] = False
    finally:
        _STEP_LOCK.release()


def step_all_running(
    *,
    market: str | None = None,
    auto_update: bool = False,
    db: LabDatabase | None = None,
) -> dict[str, Any]:
    """按 (market, universe) 共享行情上下文批量推进所有 running 组合。"""
    del auto_update
    if not _STEP_LOCK.acquire(blocking=False):
        raise RuntimeError('策略实验室正在执行推进，请稍后再试')
    try:
        _RUN_STATE['running'] = True
        _RUN_STATE['last_error'] = None
        try:
            ldb = db or LabDatabase()
            portfolios = [
                p for p in ldb.list_portfolios(market=market, include_archived=False)
                if p['status'] == 'running'
            ]
            if not portfolios:
                return {'processed': 0, 'results': [], 'message': '暂无运行中的实验组合'}

            groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for p in portfolios:
                groups.setdefault((p['market'], p['universe']), []).append(p)

            engine = DailyPortfolioEngine()
            results: list[dict[str, Any]] = []
            for (mkt, univ), grp in groups.items():
                held_all: list[str] = []
                earliest = grp[0]['last_run_date'] or grp[0]['start_date']
                needs_ema21 = False
                for p in grp:
                    d_ref = p['last_run_date'] or p['start_date']
                    if d_ref < earliest:
                        earliest = d_ref
                    if mkt == 'us' and ((p.get('plugins') or {}).get('us_exit_mode') or {}).get('mode') == 'simple':
                        needs_ema21 = True
                    held_all.extend(x['symbol'] for x in ldb.get_positions(int(p['id'])))

                ctx = _build_context_for_group(
                    market=mkt,
                    universe=univ,
                    start_date=earliest,
                    held_symbols=list(dict.fromkeys(held_all)),
                    needs_ema21=needs_ema21,
                    auto_update=False,
                )
                for p in grp:
                    try:
                        results.append(_step_single_portfolio(ldb, p, ctx, engine))
                    except Exception as exc:
                        _logger.exception(f"[Lab] 推进组合 #{p['id']} ({p['name']}) 失败: {exc}")
                        results.append({
                            'portfolio_id': int(p['id']),
                            'name': p['name'],
                            'error': str(exc),
                        })
            invalidate_cache()
            return {'processed': len(results), 'results': results}
        except Exception as exc:
            _RUN_STATE['last_error'] = str(exc)
            raise
        finally:
            _RUN_STATE['running'] = False
    finally:
        _STEP_LOCK.release()


def _estimate_stop_info(
    pos: PositionState,
    portfolio: dict[str, Any],
    reg_state: str,
    eff_trail_pct: float,
    exit_plugin=None,
) -> tuple[float | None, str]:
    if pos.sleeve == 'bullet':
        return None, 'VIX<20 或 满120日退出'
    plugin = exit_plugin
    if plugin is None:
        plugin = build_engine_bundle(
            portfolio['market'],
            portfolio['strategy_id'],
            universe=portfolio['universe'],
            params=portfolio['params'],
            plugins=portfolio.get('plugins') or {},
        ).exit_plugin
    return plugin.estimate_position_stop(pos, reg_state, eff_trail_pct, portfolio['params'])


def _load_portfolio_runtime(
    p: dict[str, Any],
    state: PortfolioState,
    *,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> tuple[MarketContext, pd.Timestamp, Any, Any, dict[str, Any]]:
    """共享加载组合行情上下文、插件包与最新大盘温度快照（供详情页与盘前清单复用）。"""
    ref_start = (date.today() - timedelta(days=90)).strftime('%Y-%m-%d')
    if p['start_date'] < ref_start:
        ref_start = p['start_date']
    held = [pos.symbol for pos in state.positions.values()]
    ctx = _build_context_for_group(
        market=p['market'],
        universe=p['universe'],
        start_date=ref_start,
        held_symbols=held,
        needs_ema21=(p['market'] == 'us' and ((p.get('plugins') or {}).get('us_exit_mode') or {}).get('mode') == 'simple'),
        preloaded_data=preloaded_data,
        preloaded_bench=preloaded_bench,
        preloaded_info=preloaded_info,
        preloaded_names=preloaded_names,
        auto_update=False,
    )
    latest_dt = ctx.all_dates[-1]
    latest_date_str = str(latest_dt.date())
    bundle = build_engine_bundle(
        p['market'],
        p['strategy_id'],
        universe=p['universe'],
        params=p['params'],
        plugins=p['plugins'],
        names=ctx.names,
    )
    reg_dec = bundle.regime.evaluate(latest_dt, ctx, bundle.params)

    if p['market'] == 'cn':
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        regime_info = latest_cn_regime_snapshot(
            ctx.bench_close,
            ctx.breadth_series,
            bench_name=ctx.bench_name,
            bear_brake_pct=float(dflt.get('bear_brake_pct', -0.08)),
        )
        regime_info['bear_mode'] = ((p.get('plugins') or {}).get('cn_regime') or {}).get('bear_mode', 'strict_zero')
        regime_info['state'] = reg_dec.state
        regime_info['allow_new'] = reg_dec.allow_new
        regime_info['eff_max_pos'] = reg_dec.eff_max_pos
        regime_info['block_reason'] = reg_dec.block_reason
    else:
        vix_val = float(ctx.vix_close.loc[latest_dt]) if (not ctx.vix_close.empty and latest_dt in ctx.vix_close.index) else None
        br_val = float(ctx.breadth_series.loc[latest_dt]) if (not ctx.breadth_series.empty and latest_dt in ctx.breadth_series.index) else None
        mss_val = compute_mss(ctx.bench_close, vix_val, br_val)
        spy_dd_val = float(ctx.spy_252d_dd.loc[latest_dt]) if latest_dt in ctx.spy_252d_dd.index else None
        regime_info = {
            'available': True,
            'as_of': latest_date_str,
            'bench_name': 'SPY',
            'bench_close': round(float(ctx.bench_close.loc[latest_dt]), 2),
            'vix': round(vix_val, 2) if vix_val is not None else None,
            'spy_252d_dd': round(spy_dd_val, 4) if spy_dd_val is not None else None,
            'breadth_pct': round(br_val, 4) if br_val is not None else None,
            'score': round(mss_val, 4),
            'state': reg_dec.state,
            'label': mss_label(mss_val),
            'allow_new': reg_dec.allow_new,
            'eff_max_pos': reg_dec.eff_max_pos,
            'block_reason': reg_dec.block_reason,
        }
    return ctx, latest_dt, bundle, reg_dec, regime_info


def get_portfolio_detail(
    portfolio_id: int,
    *,
    include_preview: bool = True,
    db: LabDatabase | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    ldb = db or LabDatabase()
    p = ldb.get_portfolio(portfolio_id)
    if p is None:
        raise ValueError(f'组合不存在: {portfolio_id}')

    cache_key = (int(portfolio_id), p.get('last_run_date'), p.get('updated_at'), bool(include_preview))
    if db is None and preloaded_data is None:
        with _CACHE_LOCK:
            hit = _DETAIL_CACHE.get(cache_key)
            if hit and (time.time() - hit[0]) < _CACHE_TTL_SEC:
                return hit[1]

    snaps = ldb.get_snapshots(portfolio_id, limit=1000)
    stats = ldb.get_closed_stats(portfolio_id)
    metrics = _compute_metrics(p, snaps, stats)
    state = _load_state_from_db(ldb, p)

    # 加载本地上下文用于现价估值、大盘温度与下日候选预览
    ctx: MarketContext | None = None
    bundle = None
    regime_info: dict[str, Any] = {'available': False}
    preview: dict[str, Any] | None = None
    eff_trail_pct = float(p['params'].get('trail_stop_pct', -0.08))
    cur_reg_state = 'neutral'

    try:
        ctx, latest_dt, bundle, reg_dec, regime_info = _load_portfolio_runtime(
            p,
            state,
            preloaded_data=preloaded_data,
            preloaded_bench=preloaded_bench,
            preloaded_info=preloaded_info,
            preloaded_names=preloaded_names,
        )
        cur_reg_state = reg_dec.state
        eff_trail_pct = reg_dec.eff_trail_pct

        if include_preview and p['status'] != 'archived':
            preview = DailyPortfolioEngine().preview_next_day(latest_dt, state, ctx, bundle)
    except Exception as exc:
        _logger.debug(f'[Lab] 预览/行情上下文加载跳过 (#{portfolio_id}): {exc}')

    fallback_prices: dict[str, float] = {}
    if ctx is None and state.positions:
        syms_held = list({pos.symbol for pos in state.positions.values()})
        try:
            dl_s = (date.today() - timedelta(days=30)).strftime('%Y-%m-%d')
            if p['market'] == 'us':
                raw_px = DataStore().get(syms_held, start=dl_s, min_rows=1, auto_update=False)
            else:
                raw_px = AStockDataStore().get(syms_held, start=dl_s, min_rows=1, auto_update=False)
            for s, sdf in raw_px.items():
                if sdf is not None and not sdf.empty:
                    fallback_prices[s] = float(sdf['close'].iloc[-1])
        except Exception:
            pass

    # 构建持仓列表（含实时浮盈、权重、有效止损价）
    total_nav = float(metrics['net_liquidation']) or float(p['initial_cash'])
    positions_out: list[dict[str, Any]] = []
    for (_, _), pos in state.positions.items():
        cur_p = pos.last_close or pos.avg_cost
        if ctx is not None and pos.symbol in ctx.stock_data:
            df = ctx.stock_data[pos.symbol]
            if not df.empty:
                cur_p = float(df['close'].iloc[-1])
        elif pos.symbol in fallback_prices:
            cur_p = fallback_prices[pos.symbol]
        mv = pos.shares * cur_p
        upnl = pos.shares * (cur_p - pos.avg_cost)
        ret = (cur_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
        stop_price, stop_label = _estimate_stop_info(
            pos, p, cur_reg_state, eff_trail_pct,
            exit_plugin=bundle.exit_plugin if bundle is not None else None,
        )
        positions_out.append({
            'symbol': pos.symbol,
            'name': pos.name or (ctx.names.get(pos.symbol, pos.symbol) if ctx else pos.symbol),
            'sleeve': pos.sleeve,
            'shares': pos.shares,
            'avg_cost': round(pos.avg_cost, 4),
            'current_price': round(cur_p, 4),
            'market_value': round(mv, 2),
            'unrealized_pnl': round(upnl, 2),
            'return': round(ret, 6),
            'weight': round(mv / total_nav, 4) if total_nav > 0 else 0.0,
            'entry_date': pos.entry_date,
            'peak_price': round(max(pos.peak_price, cur_p), 4),
            'stop_price': stop_price,
            'stop_label': stop_label,
            'sector': pos.sector,
            'industry': pos.industry,
            'pending_exit_reason': pos.pending_exit_reason,
        })

    strat_meta = get_strategy(p['strategy_id'])
    res = {
        'portfolio': {
            'id': int(p['id']),
            'name': p['name'],
            'market': p['market'],
            'strategy_id': p['strategy_id'],
            'strategy_name': strat_meta.name,
            'status': p['status'],
            'is_primary': p['is_primary'],
            'universe': p['universe'],
            'universe_label': (
                get_board_config(p['universe'])['name'] if p['market'] == 'cn' else US_CORE_UNIVERSE_LABEL
            ),
            'bench_name': 'SPY' if p['market'] == 'us' else get_board_config(p['universe'])['benchmark_name'],
            'start_date': p['start_date'],
            'forward_start_date': p['forward_start_date'],
            'last_run_date': p['last_run_date'],
            'eval_day_counter': p['eval_day_counter'],
            'params': p['params'],
            'plugins': p['plugins'],
            'bullet_state': state.bullet.to_dict(),
        },
        'metrics': metrics,
        'regime': regime_info,
        'positions': positions_out,
        'next_day_preview': preview,
        'running': _RUN_STATE['running'],
        'last_error': _RUN_STATE['last_error'],
    }
    if db is None and preloaded_data is None:
        with _CACHE_LOCK:
            _DETAIL_CACHE[cache_key] = (time.time(), res)
    return res


from web.services.lab_playbook import (
    build_portfolio_playbook as _build_portfolio_playbook,
    get_earnings_alerts,
    latest_ema21_and_day_chg as _latest_ema21_and_day_chg,
)


def _estimate_initial_stop(
    ref_price: float,
    atr_val: float | None,
    portfolio: dict[str, Any],
    exit_plugin=None,
) -> tuple[float | None, float | None, str]:
    """按组合冻结参数计算新开仓的预设初始止损价、止损幅度与规则标签（委托至 ExitPlugin）。"""
    plugin = exit_plugin
    if plugin is None:
        plugin = build_engine_bundle(
            portfolio['market'],
            portfolio['strategy_id'],
            universe=portfolio['universe'],
            params=portfolio['params'],
            plugins=portfolio.get('plugins') or {},
        ).exit_plugin
    return plugin.estimate_initial_stop(ref_price, atr_val, portfolio['params'])


def get_portfolio_playbook(
    portfolio_id: int,
    *,
    db: LabDatabase | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_info: dict[str, dict] | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """生成「今日盘前决策清单」（纯本地计算，核心构建委托至 web.services.lab_playbook）。"""
    ldb = db or LabDatabase()
    p = ldb.get_portfolio(portfolio_id)
    if p is None:
        raise ValueError(f'组合不存在: {portfolio_id}')

    cache_key = ('playbook', int(portfolio_id), p.get('last_run_date'), p.get('updated_at'))
    if db is None and preloaded_data is None:
        with _CACHE_LOCK:
            hit = _DETAIL_CACHE.get(cache_key)
            if hit and (time.time() - hit[0]) < _CACHE_TTL_SEC:
                return hit[1]

    state = _load_state_from_db(ldb, p)
    ctx, latest_dt, bundle, reg_dec, regime_info = _load_portfolio_runtime(
        p,
        state,
        preloaded_data=preloaded_data,
        preloaded_bench=preloaded_bench,
        preloaded_info=preloaded_info,
        preloaded_names=preloaded_names,
    )
    res = _build_portfolio_playbook(p, state, ctx, latest_dt, bundle, reg_dec, regime_info)
    if db is None and preloaded_data is None:
        with _CACHE_LOCK:
            _DETAIL_CACHE[cache_key] = (time.time(), res)
    return res


def get_equity_curve(portfolio_id: int, *, limit: int = 1000, db: LabDatabase | None = None) -> list[dict[str, Any]]:
    ldb = db or LabDatabase()
    p = ldb.get_portfolio(portfolio_id)
    if p is None:
        raise ValueError(f'组合不存在: {portfolio_id}')
    snaps = ldb.get_snapshots(portfolio_id, limit=limit)
    if not snaps:
        return []
    init_cash = float(p['initial_cash'])
    first_bench = next((float(s['bench_close']) for s in snaps if s.get('bench_close') and float(s['bench_close']) > 0), None)
    out: list[dict[str, Any]] = []
    for s in snaps:
        bc = s.get('bench_close')
        bench_eq = round(init_cash * (float(bc) / first_bench), 2) if (bc and first_bench) else None
        out.append({
            'date': s['snapshot_date'],
            'net_liquidation': float(s['net_liquidation']),
            'cash': float(s['cash']),
            'market_value': float(s['market_value']),
            'bullet_cash': float(s.get('bullet_cash') or 0.0),
            'bullet_market_value': float(s.get('bullet_market_value') or 0.0),
            'bullet_total': round(float(s.get('bullet_cash') or 0.0) + float(s.get('bullet_market_value') or 0.0), 2),
            'bench_equity': bench_eq,
            'bench_close': bc,
            'regime_state': s.get('regime_state'),
            'positions_count': int(s.get('positions_count') or 0),
            'is_warmup': bool(s.get('is_warmup')),
        })
    return out


def get_trades(
    portfolio_id: int,
    *,
    sleeve: str | None = None,
    is_warmup: int | None = None,
    limit: int = 300,
    db: LabDatabase | None = None,
) -> list[dict[str, Any]]:
    ldb = db or LabDatabase()
    if ldb.get_portfolio(portfolio_id) is None:
        raise ValueError(f'组合不存在: {portfolio_id}')
    return ldb.get_trades(portfolio_id, sleeve=sleeve, is_warmup=is_warmup, limit=limit)


# ── 风险监控 & 杠杆监控联动（读取对应市场主组合） ─────────────


def get_primary_holdings_for_risk(
    market: str = 'us',
    *,
    db_path: str | None = None,
) -> tuple[list[str], dict[str, float]]:
    """返回指定市场主组合当前持仓代码与市值权重（供风险监控相关性计算）。"""
    ldb = LabDatabase(db_path)
    primary = ldb.get_primary_portfolio(market)
    if primary is None:
        return [], {}
    positions = ldb.get_positions(int(primary['id']))
    if not positions:
        return [], {}
    mvs: dict[str, float] = {}
    for p in positions:
        sym = str(p['symbol']).upper()
        px = float(p.get('last_close') or p['avg_cost'])
        mv = max(0.0, int(p['shares']) * px)
        mvs[sym] = mvs.get(sym, 0.0) + mv
    total = sum(mvs.values())
    if total <= 0:
        return [], {}
    syms = list(mvs.keys())
    weights = {s: round(v / total, 6) for s, v in mvs.items()}
    return syms, weights


def get_primary_summary_for_leverage(
    market: str = 'us',
    *,
    db_path: str | None = None,
) -> dict[str, Any]:
    """返回指定市场主组合的持仓与净值摘要（供杠杆压力面板个人组合计算）。"""
    ldb = LabDatabase(db_path)
    primary = ldb.get_primary_portfolio(market)
    if primary is None:
        return {'metrics': {}, 'positions': []}
    return get_portfolio_detail(int(primary['id']), include_preview=False, db=ldb)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='策略实验室统一调度入口')
    parser.add_argument('--step', action='store_true', help='推进所有运行中组合至最新交易日')
    parser.add_argument('--market', choices=('us', 'cn', 'all'), default='all')
    parser.add_argument('--no-update', action='store_true', help='纯本地模式（调度器固定传此参数）')
    args = parser.parse_args(argv)

    if args.step:
        mkt = None if args.market == 'all' else args.market
        res = step_all_running(market=mkt, auto_update=False)
        print(f"[Lab] 推进完成：共处理 {res['processed']} 个组合")
        for r in res.get('results', []):
            if 'error' in r:
                print(f"  - #{r['portfolio_id']} {r['name']} 失败: {r['error']}")
            else:
                print(
                    f"  - #{r['portfolio_id']} {r['name']}: "
                    f"推进 {r['advanced_days']} 天, 成交 {r['trades_executed']} 笔, "
                    f"截止 {r['last_run_date']}"
                )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
