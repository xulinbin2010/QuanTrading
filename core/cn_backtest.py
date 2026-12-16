"""A 股分板块日线波段回测引擎（委托至 core.engine 统一日线引擎）。

三板块严格拆池独立运行：
  - main（沪深主板）：±10%，沪深300 基准，100 股整手
  - chinext（创业板）：±20%，创业板指 基准，100 股整手
  - star（科创板）：±20%，科创50 基准，200 股起/100 股整手
"""
from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd

from core.cn_market import get_board_config
from core.engine import DailyPortfolioEngine, PortfolioState, build_cn_context
from strategies.registry import build_engine_bundle, snapshot_cn_default_params

VALID_CN_STRATEGIES = ('cn_rs_momentum', 'cn_rotation', 'cn_n_wave')


def _clean_float(val: float, default: float = 0.0) -> float:
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return default
    return float(val)


def run_cn_backtest(
    board: str = 'main',
    strategy: str = 'cn_rs_momentum',
    period: str = '1y',
    start: str | None = None,
    end: str | None = None,
    initial_cash: float = 500_000.0,
    max_positions: int | None = None,
    position_pct: float | None = None,
    stop_loss_pct: float | None = None,
    atr_stop_multiplier: float | None = None,
    atr_stop_floor: float | None = None,
    trail_activate_pct: float | None = None,
    trail_stop_pct: float | None = None,
    time_stop_days: int | None = None,
    time_stop_min_return: float = 0.03,
    rs_period: int | None = None,
    breakout_proximity_pct: float = 0.05,
    vol_surge_ratio: float = 1.2,
    avoid_limit_up_pct: float | None = None,
    rebalance_days: int | None = None,
    rotation_top_n: int | None = None,
    n_entry_mode: str | None = None,
    max_pullback_days: int | None = None,
    shrink_vol_ratio: float | None = None,
    regime_enabled: bool = True,
    bear_mode: str | None = None,
    breadth_override_pct: float | None = None,
    force_flat_in_bear: bool = False,
    max_entry_slippage: float = 0.02,
    comm_rate: float = 0.00025,
    min_comm: float = 5.0,
    stamp_tax: float = 0.0005,
    daily: bool = True,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """运行 A 股分板块回测（通过统一日线引擎），返回统一报告结构。"""
    bcfg = get_board_config(board)
    if strategy not in VALID_CN_STRATEGIES:
        raise ValueError(f'未知 A 股策略: {strategy}，可选: {", ".join(VALID_CN_STRATEGIES)}')

    dflt = bcfg['defaults']
    eff_max_pos_cfg = int(max_positions if max_positions is not None else dflt['max_positions'])
    eff_pos_pct = float(position_pct if position_pct is not None else dflt['position_pct'])
    eff_stop_loss = float(stop_loss_pct if stop_loss_pct is not None else dflt['stop_loss_pct'])
    eff_atr_mult = float(atr_stop_multiplier if atr_stop_multiplier is not None else dflt['atr_stop_multiplier'])
    eff_atr_floor = float(atr_stop_floor if atr_stop_floor is not None else dflt['atr_stop_floor'])
    eff_trail_act = float(trail_activate_pct if trail_activate_pct is not None else dflt['trail_activate_pct'])
    eff_trail_pct = float(trail_stop_pct if trail_stop_pct is not None else dflt['trail_stop_pct'])
    eff_rs_period = int(rs_period if rs_period is not None else dflt['rs_period'])
    eff_avoid_lup = float(avoid_limit_up_pct if avoid_limit_up_pct is not None else dflt['avoid_limit_up_pct'])
    eff_rebalance = int(rebalance_days if rebalance_days is not None else dflt['rebalance_days'])
    eff_rot_top_n = int(rotation_top_n if rotation_top_n is not None else dflt['rotation_top_n'])
    eff_time_stop = int(
        time_stop_days if time_stop_days is not None else (12 if strategy == 'cn_n_wave' else 20)
    )
    eff_n_entry_mode = str(n_entry_mode or 'auto')
    eff_max_pullback = int(max_pullback_days if max_pullback_days is not None else 10)
    eff_shrink_ratio = float(shrink_vol_ratio if shrink_vol_ratio is not None else 0.60)
    eff_bear_mode = bear_mode if bear_mode is not None else ('strict_zero' if regime_enabled else 'off')

    if start:
        bt_start = pd.Timestamp(start)
        bt_end = pd.Timestamp(end) if end else pd.Timestamp.today()
    else:
        period_days = {'3mo': 63, '6mo': 126, '1y': 252, '2y': 504}
        bt_days = period_days.get(period, 252)
        bt_end = pd.Timestamp.today()
        bt_start = bt_end - timedelta(days=int(bt_days * 1.55))

    ctx = build_cn_context(
        board=board,
        start_date=bt_start.strftime('%Y-%m-%d'),
        end_date=bt_end.strftime('%Y-%m-%d'),
        filter_stale_tradable=False,
        breadth_override_pct=breadth_override_pct,
        preloaded_data=preloaded_data,
        preloaded_bench=preloaded_bench,
        preloaded_names=preloaded_names,
        lookback_days=160,
    )

    all_dates = ctx.all_dates
    if start:
        bt_start_idx = max(63, int(all_dates.searchsorted(bt_start)))
    else:
        bt_days = {'3mo': 63, '6mo': 126, '1y': 252, '2y': 504}.get(period, 252)
        bt_start_idx = max(63, len(all_dates) - bt_days)

    if bt_start_idx >= len(all_dates) - 1:
        raise RuntimeError('回测有效交易日不足，请扩大日期范围或先补齐数据')

    params = snapshot_cn_default_params(board, {
        'max_positions': eff_max_pos_cfg,
        'position_pct': eff_pos_pct,
        'stop_loss_pct': eff_stop_loss,
        'atr_stop_multiplier': eff_atr_mult,
        'atr_stop_floor': eff_atr_floor,
        'trail_activate_pct': eff_trail_act,
        'trail_stop_pct': eff_trail_pct,
        'rs_period': eff_rs_period,
        'breakout_proximity_pct': breakout_proximity_pct,
        'vol_surge_ratio': vol_surge_ratio,
        'avoid_limit_up_pct': eff_avoid_lup,
        'rebalance_days': eff_rebalance,
        'rotation_top_n': eff_rot_top_n,
        'n_entry_mode': eff_n_entry_mode,
        'max_pullback_days': eff_max_pullback,
        'shrink_vol_ratio': eff_shrink_ratio,
        'time_stop_days': eff_time_stop,
        'time_stop_min_return': time_stop_min_return,
        'max_entry_slippage': max_entry_slippage,
        'comm_rate': comm_rate,
        'min_comm': min_comm,
        'stamp_tax': stamp_tax,
    })
    bundle = build_engine_bundle(
        'cn',
        strategy,
        universe=board,
        params=params,
        plugins={'cn_regime': {'bear_mode': eff_bear_mode, 'force_flat_in_bear': force_flat_in_bear}},
        names=ctx.names,
    )

    state = PortfolioState(cash=float(initial_cash))
    # 首日 bt_start_idx 仅做基准快照与收盘信号评估（不在 bt_start_idx 开盘交易）
    engine = DailyPortfolioEngine()
    prep = bundle.strategy.prepare(ctx, bundle.params)

    # 先跑 bt_start_idx 的收盘估值（prev_date=None 表示不执行开盘撮合）
    first_date = all_dates[bt_start_idx]
    first_res = engine.step_one_day(
        cur_date=first_date,
        prev_date=None,
        state=state,
        ctx=ctx,
        bundle=bundle,
        prepared=prep,
        record_holdings=daily,
    )
    day_results = [first_res]
    if bt_start_idx + 1 < len(all_dates):
        rest_res, _ = engine.run_range(
            list(all_dates[bt_start_idx + 1:]),
            state,
            ctx,
            bundle,
            prepared=prep,
            record_holdings=daily,
            initial_rebalance=False,
        )
        day_results.extend(rest_res)

    bench_base = float(ctx.bench_close.iloc[bt_start_idx])
    equity_curve: list[dict[str, Any]] = []
    daily_holdings: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    regime_counts = {'bull': 0, 'neutral': 0, 'bear': 0}
    total_commission = 0.0
    limit_up_skipped = 0
    limit_down_deferred = 0
    suspended_deferred = 0

    for r in day_results:
        snap = r.snapshot
        d_ts = pd.Timestamp(snap.snapshot_date)
        regime_counts[r.regime_state] = regime_counts.get(r.regime_state, 0) + 1
        limit_up_skipped += r.limit_up_skipped
        limit_down_deferred += r.limit_down_deferred
        suspended_deferred += r.suspended_deferred

        bench_eq = float(initial_cash) * (float(ctx.bench_close.loc[d_ts]) / bench_base)
        equity_curve.append({
            'date': snap.snapshot_date,
            'equity': round(float(snap.net_liquidation), 2),
            'bench_equity': round(bench_eq, 2),
            'regime': r.regime_state,
        })
        if daily:
            daily_holdings.append({
                'date': snap.snapshot_date,
                'equity': round(float(snap.net_liquidation), 2),
                'regime': r.regime_state,
                'holdings': snap.holdings,
            })
        for f in r.fills:
            total_commission += float(f.commission)
            if f.action == 'SELL':
                pos_buy_comm = round(float(f.shares) * float(f.entry_price or 0.0) * comm_rate, 2)
                trades.append({
                    'symbol': f.symbol,
                    'name': f.name,
                    'entry_date': f.entry_date or snap.snapshot_date,
                    'exit_date': f.trade_date,
                    'entry_price': round(float(f.entry_price or 0.0), 2),
                    'exit_price': round(float(f.price), 2),
                    'qty': int(f.shares),
                    'pnl': round(float(f.pnl or 0.0), 2),
                    'return': round(float(f.ret or 0.0), 6),
                    'days_held': int(f.days_held or 0),
                    'exit_reason': f.reason,
                    'commission': round(float(f.commission) + max(min_comm, pos_buy_comm), 2),
                })

    eq_series = pd.Series([p['equity'] for p in equity_curve], dtype=float)
    final_equity = float(eq_series.iloc[-1]) if not eq_series.empty else float(initial_cash)
    total_return = (final_equity - initial_cash) / initial_cash
    n_days = max(len(eq_series), 1)
    annual_return = (1.0 + total_return) ** (252.0 / n_days) - 1.0 if total_return > -1.0 else -1.0

    bench_final = float(equity_curve[-1]['bench_equity']) if equity_curve else float(initial_cash)
    bench_return = (bench_final - initial_cash) / initial_cash
    excess_return = total_return - bench_return

    rets = eq_series.pct_change().dropna()
    sharpe = float(np.sqrt(252.0) * rets.mean() / rets.std()) if (len(rets) > 1 and rets.std() > 0) else 0.0
    roll_max = eq_series.cummax()
    max_dd = float(((eq_series / roll_max) - 1.0).min()) if not eq_series.empty else 0.0

    wins = [t for t in trades if t['pnl'] > 0]
    win_rate = len(wins) / len(trades) if trades else 0.0
    avg_hold = float(np.mean([t['days_held'] for t in trades])) if trades else 0.0

    open_positions = []
    for (_, _), pos in state.positions.items():
        cur_p = float(pos.last_close)
        open_positions.append({
            'symbol': pos.symbol,
            'name': pos.name or ctx.names.get(pos.symbol, pos.symbol),
            'qty': int(pos.shares),
            'entry_date': pos.entry_date,
            'entry_price': round(float(pos.avg_cost), 2),
            'current_price': round(cur_p, 2),
            'return': round((cur_p - pos.avg_cost) / pos.avg_cost, 4) if pos.avg_cost > 0 else 0.0,
            'market_value': round(pos.shares * cur_p, 2),
        })

    return {
        'params': {
            'board': board,
            'board_name': bcfg['name'],
            'strategy': strategy,
            'benchmark': bcfg['benchmark'],
            'benchmark_name': bcfg['benchmark_name'],
            'start': equity_curve[0]['date'] if equity_curve else start,
            'end': equity_curve[-1]['date'] if equity_curve else end,
            'initial_cash': initial_cash,
            'max_positions': eff_max_pos_cfg,
            'position_pct': eff_pos_pct,
            'stop_loss_pct': eff_stop_loss,
            'atr_stop_multiplier': eff_atr_mult,
            'trail_activate_pct': eff_trail_act,
            'trail_stop_pct': eff_trail_pct,
            'rs_period': eff_rs_period,
            'rebalance_days': eff_rebalance,
            'rotation_top_n': eff_rot_top_n,
            'n_entry_mode': eff_n_entry_mode,
            'max_pullback_days': eff_max_pullback,
            'shrink_vol_ratio': eff_shrink_ratio,
            'time_stop_days': eff_time_stop,
            'regime_enabled': bool(eff_bear_mode != 'off'),
            'bear_mode': eff_bear_mode,
            'breadth_override_pct': float(breadth_override_pct) if breadth_override_pct is not None else None,
            'force_flat_in_bear': bool(force_flat_in_bear),
            'universe_count': len(ctx.stock_data),
        },
        'summary': {
            'total_return': round(_clean_float(total_return), 4),
            'annual_return': round(_clean_float(annual_return), 4),
            'bench_return': round(_clean_float(bench_return), 4),
            'excess_return': round(_clean_float(excess_return), 4),
            'sharpe': round(_clean_float(sharpe), 2),
            'max_drawdown': round(_clean_float(max_dd), 4),
            'win_rate': round(_clean_float(win_rate), 4),
            'total_trades': len(trades),
            'avg_hold_days': round(_clean_float(avg_hold), 1),
            'initial_cash': round(float(initial_cash), 2),
            'final_equity': round(_clean_float(final_equity, initial_cash), 2),
            'total_commission': round(_clean_float(total_commission), 2),
            'bull_days': int(regime_counts.get('bull', 0)),
            'neutral_days': int(regime_counts.get('neutral', 0)),
            'bear_days': int(regime_counts.get('bear', 0)),
            'limit_up_skipped': int(limit_up_skipped),
            'limit_down_deferred': int(limit_down_deferred),
            'suspended_deferred': int(suspended_deferred),
            'benchmark_name': bcfg['benchmark_name'],
        },
        'equity_curve': equity_curve,
        'trades': trades,
        'open_positions': open_positions,
        'daily_holdings': daily_holdings,
    }
