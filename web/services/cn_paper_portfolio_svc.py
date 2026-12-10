"""A 股本地模拟盘引擎（CN Paper Portfolio Service，零券商依赖）。

运行 A 股分板块日线量化策略（严格拆池独立运行，绝不混板）：
  - cn_rs_momentum：RS 趋势动量 + 多层止损（默认，主板 63 日 RS / 突破 / 放量 / 多头）
  - cn_rotation   ：周期动能轮动（按 rebalance_days 周期换入综合动能 Top N）

设计原则：
  - 严格 T-1 收盘生成信号 → T 日开盘撮合 → T 日收盘估值落盘，绝无前瞻偏差
  - 完整模拟 A 股制度：T+1 锁仓、一字涨跌停跳过/顺延、100/200 股整手、万 2.5 佣金（最低 5 元）+ 卖出万 5 印花税
  - 独立持久化至 data/quantrading.db 的 cn_paper_* 四张表，不触碰美股 paper_* 表
  - 仅读取本地 data/stocks_a/ Parquet，不内嵌联网补齐（收口至「任务调度」）
"""
from __future__ import annotations

import argparse
import logging
import math
import sys
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.cn_backtest import VALID_CN_STRATEGIES
from core.cn_data_store import AStockDataStore, standardize_ohlcv_df
from core.cn_market import (
    VALID_CN_BOARDS,
    calc_cn_commission,
    classify_cn_board,
    get_board_config,
    is_cn_tradable_code,
    is_limit_down_blocked,
    is_limit_up_blocked,
    round_cn_buy_shares,
)
from core.cn_paper_db import CNPaperDatabase
from core.cn_regime import (
    compute_cn_regime_series,
    effective_regime_limits,
    latest_cn_regime_snapshot,
)
from core.cn_universe import get_cn_names, get_cn_tickers
from strategies.cn_rotation import compute_rotation_scores
from strategies.cn_rs_momentum import CNRsMomentumStrategy
from strategies.factors.atr import compute_atr

_logger = logging.getLogger(__name__)
_STEP_LOCK = threading.Lock()
_RUN_STATE: dict[str, Any] = {'running': False, 'last_error': None}
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_CACHE: dict[tuple, dict[str, Any]] = {}


def invalidate_summary_cache() -> None:
    """清理 A 股模拟盘摘要缓存（数据补齐/推进/重置后调用）。"""
    with _SUMMARY_LOCK:
        _SUMMARY_CACHE.clear()

DEFAULT_BOARD = 'main'
DEFAULT_STRATEGY = 'cn_rs_momentum'
DEFAULT_INITIAL_CASH = 50000.0
DEFAULT_MAX_POSITIONS = 4
DEFAULT_POSITION_PCT = 0.25
DEFAULT_REBALANCE_DAYS = 10
DEFAULT_TIME_STOP_DAYS = 20
DEFAULT_TIME_STOP_MIN_RETURN = 0.03
DEFAULT_MAX_ENTRY_SLIPPAGE = 0.02
DEFAULT_COMM_RATE = 0.00025
DEFAULT_MIN_COMM = 5.0
DEFAULT_STAMP_TAX = 0.0005

_STRATEGY_LABELS = {
    'cn_rs_momentum': 'RS 趋势动量 + 多层止损',
    'cn_rotation': '周期动能轮动',
}


def get_run_status() -> dict:
    return dict(_RUN_STATE)


def _default_start_date(days_back: int = 45) -> str:
    return (date.today() - timedelta(days=days_back)).strftime('%Y-%m-%d')


def _clean_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _compute_stop_info(
    pos: dict[str, Any],
    strategy: str,
    bcfg: dict[str, Any],
    reg_state: str,
    regime_enabled: bool,
    max_positions: int,
) -> tuple[float, str, float, float]:
    """计算单个持仓当前有效止损价及止损参数。

    返回 (effective_stop_price, stop_label, hard_line_pct, trail_limit_pct)。
    """
    dflt = bcfg['defaults']
    avg_cost = float(pos['avg_cost'])
    peak_price = max(float(pos['peak_price']), avg_cost)
    atr_val = pos.get('atr_at_entry')

    eff_stop_loss = float(dflt['stop_loss_pct'])
    eff_atr_mult = float(dflt['atr_stop_multiplier'])
    eff_atr_floor = float(dflt['atr_stop_floor'])
    eff_trail_act = float(dflt['trail_activate_pct'])
    eff_trail_pct = float(dflt['trail_stop_pct'])

    if regime_enabled:
        _, eff_trail_limit, _ = effective_regime_limits(reg_state, max_positions, eff_trail_pct)
    else:
        eff_trail_limit = eff_trail_pct

    if atr_val is not None and float(atr_val) > 0 and avg_cost > 0:
        hard_line = max(eff_atr_floor, -(eff_atr_mult * float(atr_val) / avg_cost))
        hard_label = 'ATR止损'
    else:
        hard_line = eff_stop_loss
        hard_label = '硬止损'

    hard_price = avg_cost * (1.0 + hard_line)
    peak_ret = (peak_price - avg_cost) / avg_cost if avg_cost > 0 else 0.0

    if strategy == 'cn_rs_momentum' and peak_ret >= eff_trail_act:
        trail_price = peak_price * (1.0 + eff_trail_limit)
        if trail_price >= hard_price:
            return round(trail_price, 2), '移动止盈', hard_line, eff_trail_limit
    return round(hard_price, 2), hard_label, hard_line, eff_trail_limit


def _prepare_cn_context(
    board: str,
    strategy: str,
    start_date: str,
    held_symbols: list[str],
    store: AStockDataStore | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """预加载本地行情、策略信号、ATR 与三级大盘温度（供步进与信号预览共用）。"""
    bcfg = get_board_config(board)
    dflt = bcfg['defaults']
    data_store = store or AStockDataStore()

    dl_start = (pd.Timestamp(start_date) - timedelta(days=220)).strftime('%Y-%m-%d')
    dl_end = date.today().strftime('%Y-%m-%d')

    if preloaded_bench is not None:
        bench_df = standardize_ohlcv_df(preloaded_bench)
        bench_df = bench_df[bench_df.index >= pd.Timestamp(dl_start)]
    else:
        bench_df = data_store.get_index(bcfg['benchmark'], start=dl_start, end=dl_end, auto_update=False)

    if bench_df is None or bench_df.empty or len(bench_df) < 65:
        raise RuntimeError(f'{bcfg["benchmark_name"]} ({bcfg["benchmark"]}) 本地行情不足，请先前往「任务调度」执行 A 股行情补齐')

    names = preloaded_names if preloaded_names is not None else get_cn_names(local_only=True)
    held_set = {str(s).strip() for s in held_symbols if s}

    if preloaded_data is not None:
        raw_data = {k: standardize_ohlcv_df(v) for k, v in preloaded_data.items()}
    else:
        tickers = get_cn_tickers(board, local_only=True)
        all_codes = list(dict.fromkeys(tickers + list(held_set)))
        raw_data = data_store.get(all_codes, start=dl_start, end=dl_end, min_rows=40, auto_update=False)

    bench_close = bench_df['close'].astype(float)
    all_dates = bench_df.index
    stale_cutoff = all_dates[-1] - pd.Timedelta(days=10)

    # 严格单板隔离 + 剔除 ST/退市；候选池额外过滤末日落后超 10 日历日的停牌/断档标的
    stock_data: dict[str, pd.DataFrame] = {}
    tradable_pool: dict[str, pd.DataFrame] = {}
    for code, df in raw_data.items():
        if df is None or df.empty:
            continue
        is_held = code in held_set
        if not is_held:
            if classify_cn_board(code) != board:
                continue
            if not is_cn_tradable_code(code, names.get(code)):
                continue
            if len(df) < 65:
                continue
        stock_data[code] = df
        if not is_held and df.index[-1] >= stale_cutoff:
            tradable_pool[code] = df
        elif is_held and classify_cn_board(code) == board and is_cn_tradable_code(code, names.get(code)) and len(df) >= 65 and df.index[-1] >= stale_cutoff:
            tradable_pool[code] = df

    signals: dict[str, pd.DataFrame] = {}
    if strategy == 'cn_rs_momentum':
        strat = CNRsMomentumStrategy(
            rs_period=int(dflt['rs_period']),
            breakout_proximity_pct=0.05,
            vol_surge_ratio=1.2,
            avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
        )
        strat.set_benchmark(bench_close)
        for code, df in tradable_pool.items():
            try:
                signals[code] = strat.generate_signals(df)
            except Exception:
                pass

    atr_series: dict[str, pd.Series] = {}
    for code, df in stock_data.items():
        if len(df) < 20:
            continue
        try:
            atr_series[code] = compute_atr(df.copy())['atr14']
        except Exception:
            pass

    close_cols = {c: df['close'] for c, df in tradable_pool.items() if len(df) >= 60}
    if close_cols:
        close_mat = pd.DataFrame(close_cols).reindex(all_dates).ffill()
        breadth_series = (close_mat > close_mat.rolling(60).mean()).mean(axis=1)
    else:
        breadth_series = pd.Series(0.5, index=all_dates)

    regime_df = compute_cn_regime_series(
        bench_close,
        breadth_series=breadth_series,
        bear_brake_pct=float(dflt['bear_brake_pct']),
    )
    latest_regime = latest_cn_regime_snapshot(
        bench_close,
        breadth_series,
        bench_name=bcfg['benchmark_name'],
        bear_brake_pct=float(dflt['bear_brake_pct']),
    )

    return {
        'board': board,
        'bcfg': bcfg,
        'bench_df': bench_df,
        'bench_close': bench_close,
        'all_dates': all_dates,
        'names': names,
        'stock_data': stock_data,
        'tradable_pool': tradable_pool,
        'signals': signals,
        'atr_series': atr_series,
        'breadth_series': breadth_series,
        'regime_df': regime_df,
        'latest_regime': latest_regime,
    }


def _evaluate_close_signals(
    eval_date: pd.Timestamp,
    account: dict[str, Any],
    positions: dict[str, dict[str, Any]],
    ctx: dict[str, Any],
    eval_day_counter: int,
) -> dict[str, Any]:
    """根据 eval_date（收盘已知数据）生成次日开盘的拟卖出与拟买入计划。"""
    bcfg = ctx['bcfg']
    dflt = bcfg['defaults']
    strategy = account['strategy']
    regime_enabled = bool(account['regime_enabled'])
    force_flat_in_bear = bool(account['force_flat_in_bear'])
    max_positions = int(account['max_positions'])
    rebalance_days = max(1, int(account['rebalance_days']))
    rotation_top_n = max(1, int(account.get('rotation_top_n') or max_positions))

    reg_df = ctx['regime_df']
    reg_state = str(reg_df.loc[eval_date, 'state']) if eval_date in reg_df.index else 'neutral'
    if regime_enabled:
        eff_max_pos, eff_trail_limit, allow_new = effective_regime_limits(
            reg_state, max_positions, float(dflt['trail_stop_pct'])
        )
    else:
        eff_max_pos, eff_trail_limit, allow_new = max_positions, float(dflt['trail_stop_pct']), True

    if strategy == 'cn_rotation':
        eff_max_pos = max(1, min(eff_max_pos, rotation_top_n)) if allow_new else 0

    sells: dict[str, str] = {}
    for sym, pos in positions.items():
        if pos.get('pending_exit_reason'):
            sells[sym] = str(pos['pending_exit_reason'])

    if regime_enabled and force_flat_in_bear and reg_state == 'bear':
        for sym in positions:
            sells.setdefault(sym, '弱市清仓')
        return {
            'reg_state': reg_state,
            'eff_max_pos': 0,
            'allow_new': False,
            'sells': sells,
            'buys': [],
            'block_reason': '大盘弱市避险（触发弱市清仓）',
        }

    # 持仓止损 / 止盈 / 时间止损检查
    for sym, pos in positions.items():
        if sym in sells:
            continue
        df = ctx['stock_data'].get(sym)
        if df is None or eval_date not in df.index:
            continue
        close_p = float(df.loc[eval_date, 'close'])
        avg_cost = float(pos['avg_cost'])
        if avg_cost <= 0:
            continue
        ret = (close_p - avg_cost) / avg_cost
        peak_p = max(float(pos['peak_price']), close_p)
        peak_ret = (peak_p - avg_cost) / avg_cost
        trail_ret = (close_p - peak_p) / peak_p if peak_p > 0 else 0.0

        _, _, hard_line, _ = _compute_stop_info(
            pos, strategy, bcfg, reg_state, regime_enabled, max_positions
        )
        if ret <= hard_line:
            sells[sym] = '硬止损'
            continue
        if strategy == 'cn_rs_momentum':
            if peak_ret >= float(dflt['trail_activate_pct']) and trail_ret <= eff_trail_limit:
                sells[sym] = '移动止盈'
                continue
            entry_ts = pd.Timestamp(pos['entry_date'])
            days_held = int((eval_date - entry_ts).days)
            if DEFAULT_TIME_STOP_DAYS > 0 and days_held >= DEFAULT_TIME_STOP_DAYS and ret < DEFAULT_TIME_STOP_MIN_RETURN:
                sells[sym] = '时间止损'
                continue

    buys: list[dict[str, Any]] = []
    block_reason: str | None = None
    if not allow_new:
        block_reason = '当前处于弱市避险状态，大盘温度风控已暂停新开仓'

    if strategy == 'cn_rs_momentum':
        if allow_new:
            for code, sig_df in ctx['signals'].items():
                if code in positions or eval_date not in sig_df.index:
                    continue
                row = sig_df.loc[eval_date]
                if int(row['signal']) == 1:
                    buys.append({
                        'symbol': code,
                        'name': ctx['names'].get(code, code),
                        'close': round(float(row['close']), 2),
                        'score': round(_clean_float(row['rs_score']), 4),
                        'score_label': 'RS评分',
                        'vol_ratio': round(_clean_float(row.get('vol_ratio')), 2),
                        'reason': 'RS动量买入',
                    })
            buys.sort(key=lambda x: x['score'], reverse=True)
    else:
        # cn_rotation：仅在调仓周期触发换仓
        is_rebalance_day = (eval_day_counter % rebalance_days == 0)
        if is_rebalance_day:
            rot_top = max(1, min(rotation_top_n, eff_max_pos)) if allow_new else 0
            if rot_top > 0:
                ranked = compute_rotation_scores(
                    ctx['tradable_pool'],
                    ctx['bench_close'],
                    eval_date,
                    avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
                    names=ctx['names'],
                )
                eligible = [r for r in ranked if not r.get('near_limit_up')]
                target_items = eligible[:rot_top]
                target_set = {r['symbol'] for r in target_items}
                for sym in positions:
                    if sym not in target_set and sym not in sells:
                        sells[sym] = '轮动调出'
                for r in target_items:
                    if r['symbol'] not in positions:
                        buys.append({
                            'symbol': r['symbol'],
                            'name': r.get('name') or ctx['names'].get(r['symbol'], r['symbol']),
                            'close': round(float(r['close']), 2),
                            'score': round(_clean_float(r['composite']), 2),
                            'score_label': '轮动分',
                            'vol_ratio': None,
                            'reason': '轮动调入',
                        })
        elif allow_new:
            rem_days = rebalance_days - (eval_day_counter % rebalance_days)
            block_reason = f'非轮动调仓日（距下次调仓还有 {rem_days} 个交易日）'

    return {
        'reg_state': reg_state,
        'eff_max_pos': eff_max_pos,
        'allow_new': allow_new,
        'sells': sells,
        'buys': buys,
        'block_reason': block_reason,
    }


def _last_known_close(df: pd.DataFrame | None, as_of: pd.Timestamp, fallback: float) -> float:
    if df is None or df.empty:
        return fallback
    sub = df[df.index <= as_of]
    if sub.empty:
        return fallback
    return float(sub['close'].iloc[-1])


def step_to_latest(
    *,
    auto_update: bool = False,
    db: CNPaperDatabase | None = None,
    store: AStockDataStore | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """按交易日幂等推进 A 股本地模拟盘至本地最新收盘日。"""
    del auto_update  # 严格遵循「行情补齐收口至任务调度」，模拟盘推进仅读本地 Parquet
    with _STEP_LOCK:
        _RUN_STATE['running'] = True
        _RUN_STATE['last_error'] = None
        try:
            pdb = db or CNPaperDatabase()
            account = pdb.ensure_account(
                board=DEFAULT_BOARD,
                strategy=DEFAULT_STRATEGY,
                initial_cash=DEFAULT_INITIAL_CASH,
                max_positions=DEFAULT_MAX_POSITIONS,
                position_pct=DEFAULT_POSITION_PCT,
                rebalance_days=DEFAULT_REBALANCE_DAYS,
                rotation_top_n=DEFAULT_MAX_POSITIONS,
                regime_enabled=True,
                force_flat_in_bear=False,
                start_date=_default_start_date(45),
            )
            board = account['board']
            strategy = account['strategy']
            positions_list = pdb.get_positions()
            positions: dict[str, dict[str, Any]] = {p['symbol']: dict(p) for p in positions_list}

            ctx = _prepare_cn_context(
                board=board,
                strategy=strategy,
                start_date=account['start_date'],
                held_symbols=list(positions.keys()),
                store=store,
                preloaded_data=preloaded_data,
                preloaded_bench=preloaded_bench,
                preloaded_names=preloaded_names,
            )

            all_dates = ctx['all_dates']
            bench_close = ctx['bench_close']
            bcfg = ctx['bcfg']
            limit_pct = float(bcfg['limit_pct'])

            last_run = account.get('last_run_date')
            if last_run:
                target_dates = [d for d in all_dates if d > pd.Timestamp(last_run)]
            else:
                start_ts = pd.Timestamp(account['start_date'])
                target_dates = [d for d in all_dates if d >= start_ts]
                if not target_dates and len(all_dates) > 0:
                    target_dates = [all_dates[-1]]

            if not target_dates:
                return {
                    'days_processed': 0,
                    'trades_executed': 0,
                    'last_run_date': last_run,
                    'latest_market_date': str(all_dates[-1].date()),
                    'message': '已是最新交易日，无需推进',
                }

            cash = float(account['cash'])
            eval_day_counter = int(account.get('eval_day_counter') or 0)
            trades_executed = 0
            limit_up_skipped = 0
            limit_down_deferred = 0

            for cur_date in target_dates:
                cur_str = str(cur_date.date())
                date_idx = int(all_dates.get_loc(cur_date))
                prev_date = all_dates[date_idx - 1] if date_idx > 0 else None

                # ── 1 & 2. 按 T-1 收盘信号在 T 日开盘撮合 ──
                if prev_date is not None:
                    plan = _evaluate_close_signals(prev_date, account, positions, ctx, eval_day_counter)
                    sells_plan: dict[str, str] = plan['sells']
                    buys_plan: list[dict[str, Any]] = plan['buys']
                    allow_new = bool(plan['allow_new'])
                    eff_max_pos = int(plan['eff_max_pos'])

                    # 1) 开盘卖出（T+1 锁仓 + 停牌/一字跌停顺延持久化）
                    for sym, reason in list(sells_plan.items()):
                        pos = positions.get(sym)
                        if pos is None:
                            continue
                        # T+1 制度：当日买入的股份不可当日卖出
                        if pos['entry_date'] == cur_str:
                            pos['pending_exit_reason'] = reason
                            pdb.upsert_position(
                                symbol=sym,
                                name=pos['name'],
                                shares=int(pos['shares']),
                                avg_cost=float(pos['avg_cost']),
                                entry_date=pos['entry_date'],
                                peak_price=float(pos['peak_price']),
                                buy_commission=float(pos.get('buy_commission') or 0.0),
                                atr_at_entry=pos.get('atr_at_entry'),
                                pending_exit_reason=reason,
                            )
                            continue
                        df = ctx['stock_data'].get(sym)
                        if df is None or cur_date not in df.index:
                            # 停牌顺延
                            pos['pending_exit_reason'] = reason
                            pdb.upsert_position(
                                symbol=sym,
                                name=pos['name'],
                                shares=int(pos['shares']),
                                avg_cost=float(pos['avg_cost']),
                                entry_date=pos['entry_date'],
                                peak_price=float(pos['peak_price']),
                                buy_commission=float(pos.get('buy_commission') or 0.0),
                                atr_at_entry=pos.get('atr_at_entry'),
                                pending_exit_reason=reason,
                            )
                            continue
                        loc = int(df.index.get_loc(cur_date))
                        row = df.iloc[loc]
                        prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else float(row['open'])
                        open_p = float(row['open'])
                        high_p = float(row['high'])
                        low_p = float(row['low'])
                        if is_limit_down_blocked(open_p, high_p, low_p, prev_close, limit_pct):
                            limit_down_deferred += 1
                            pos['pending_exit_reason'] = reason
                            pdb.upsert_position(
                                symbol=sym,
                                name=pos['name'],
                                shares=int(pos['shares']),
                                avg_cost=float(pos['avg_cost']),
                                entry_date=pos['entry_date'],
                                peak_price=float(pos['peak_price']),
                                buy_commission=float(pos.get('buy_commission') or 0.0),
                                atr_at_entry=pos.get('atr_at_entry'),
                                pending_exit_reason=reason,
                            )
                            continue

                        shares = int(pos['shares'])
                        avg_cost = float(pos['avg_cost'])
                        buy_comm = float(pos.get('buy_commission') or 0.0)
                        sell_comm = calc_cn_commission(
                            shares, open_p, is_sell=True,
                            comm_rate=DEFAULT_COMM_RATE, min_comm=DEFAULT_MIN_COMM, stamp_tax=DEFAULT_STAMP_TAX,
                        )
                        cash += shares * open_p - sell_comm
                        pnl = shares * open_p - sell_comm - shares * avg_cost - buy_comm
                        ret = (open_p - avg_cost) / avg_cost if avg_cost > 0 else 0.0

                        pdb.add_trade(
                            trade_date=cur_str,
                            symbol=sym,
                            name=pos['name'],
                            action='SELL',
                            shares=shares,
                            price=round(open_p, 4),
                            commission=round(sell_comm, 2),
                            pnl=round(pnl, 2),
                            ret=round(ret, 6),
                            reason=reason,
                        )
                        pdb.delete_position(sym)
                        positions.pop(sym, None)
                        trades_executed += 1

                    # 2) 开盘买入（一字涨停跳过 + 滑点保护 + 整手买入 + 佣金）
                    if allow_new and buys_plan and len(positions) < eff_max_pos:
                        open_nav = cash
                        for s, p in positions.items():
                            sdf = ctx['stock_data'].get(s)
                            if sdf is not None and cur_date in sdf.index:
                                px = float(sdf.loc[cur_date, 'open'])
                            else:
                                px = _last_known_close(sdf, cur_date, float(p['avg_cost']))
                            open_nav += int(p['shares']) * px

                        slots = eff_max_pos - len(positions)
                        pos_pct = float(account['position_pct'])
                        executed = 0
                        for cand in buys_plan:
                            if executed >= slots:
                                break
                            sym = cand['symbol']
                            if sym in positions:
                                continue
                            df = ctx['stock_data'].get(sym)
                            if df is None or cur_date not in df.index:
                                continue
                            loc = int(df.index.get_loc(cur_date))
                            row = df.iloc[loc]
                            open_p = float(row['open'])
                            high_p = float(row['high'])
                            low_p = float(row['low'])
                            close_p = float(row['close'])
                            prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else open_p
                            if is_limit_up_blocked(open_p, high_p, low_p, prev_close, limit_pct):
                                limit_up_skipped += 1
                                continue
                            if prev_close > 0 and open_p > prev_close * (1.0 + DEFAULT_MAX_ENTRY_SLIPPAGE):
                                continue

                            budget = min(open_nav * pos_pct, cash * 0.995)
                            qty = round_cn_buy_shares(board, budget, open_p)
                            if qty <= 0:
                                continue
                            comm = calc_cn_commission(
                                qty, open_p, is_sell=False,
                                comm_rate=DEFAULT_COMM_RATE, min_comm=DEFAULT_MIN_COMM, stamp_tax=DEFAULT_STAMP_TAX,
                            )
                            cost = qty * open_p + comm
                            if cost > cash:
                                qty = round_cn_buy_shares(board, max(0.0, cash - DEFAULT_MIN_COMM - 20.0), open_p)
                                if qty <= 0:
                                    continue
                                comm = calc_cn_commission(
                                    qty, open_p, is_sell=False,
                                    comm_rate=DEFAULT_COMM_RATE, min_comm=DEFAULT_MIN_COMM, stamp_tax=DEFAULT_STAMP_TAX,
                                )
                                cost = qty * open_p + comm
                                if cost > cash:
                                    continue

                            cash -= cost
                            atr_val = None
                            if sym in ctx['atr_series'] and prev_date in ctx['atr_series'][sym].index:
                                av = ctx['atr_series'][sym].loc[prev_date]
                                if pd.notna(av) and float(av) > 0:
                                    atr_val = float(av)

                            sym_name = ctx['names'].get(sym, sym)
                            peak_p = max(open_p, close_p)
                            new_pos = {
                                'symbol': sym,
                                'name': sym_name,
                                'shares': int(qty),
                                'avg_cost': open_p,
                                'buy_commission': comm,
                                'entry_date': cur_str,
                                'peak_price': peak_p,
                                'atr_at_entry': atr_val,
                                'pending_exit_reason': None,
                            }
                            pdb.upsert_position(**new_pos)
                            pdb.add_trade(
                                trade_date=cur_str,
                                symbol=sym,
                                name=sym_name,
                                action='BUY',
                                shares=int(qty),
                                price=round(open_p, 4),
                                commission=round(comm, 2),
                                pnl=None,
                                ret=None,
                                reason=cand.get('reason') or '策略买入',
                            )
                            positions[sym] = new_pos
                            executed += 1
                            trades_executed += 1

                    eval_day_counter += 1

                # ── 3. T 日收盘估值、刷新 peak_price 与净值快照 ──
                market_value = 0.0
                unrealized_pnl = 0.0
                for sym, pos in positions.items():
                    df = ctx['stock_data'].get(sym)
                    close_p = _last_known_close(df, cur_date, float(pos['avg_cost']))
                    new_peak = max(float(pos['peak_price']), close_p)
                    if new_peak > float(pos['peak_price']):
                        pos['peak_price'] = new_peak
                        pdb.upsert_position(
                            symbol=sym,
                            name=pos['name'],
                            shares=int(pos['shares']),
                            avg_cost=float(pos['avg_cost']),
                            entry_date=pos['entry_date'],
                            peak_price=new_peak,
                            buy_commission=float(pos.get('buy_commission') or 0.0),
                            atr_at_entry=pos.get('atr_at_entry'),
                            pending_exit_reason=pos.get('pending_exit_reason'),
                        )
                    mv = int(pos['shares']) * close_p
                    market_value += mv
                    unrealized_pnl += (close_p - float(pos['avg_cost'])) * int(pos['shares'])

                stats = pdb.get_closed_stats()
                net_liq = cash + market_value
                bench_val = float(bench_close.loc[cur_date]) if cur_date in bench_close.index else None
                cur_reg_state = str(ctx['regime_df'].loc[cur_date, 'state']) if cur_date in ctx['regime_df'].index else 'neutral'

                pdb.upsert_snapshot(
                    snapshot_date=cur_str,
                    net_liquidation=round(net_liq, 2),
                    cash=round(cash, 2),
                    market_value=round(market_value, 2),
                    unrealized_pnl=round(unrealized_pnl, 2),
                    realized_pnl=stats['realized_pnl'],
                    bench_close=bench_val,
                    regime_state=cur_reg_state,
                    positions_count=len(positions),
                )
                pdb.update_account_state(cash=round(cash, 2), last_run_date=cur_str, eval_day_counter=eval_day_counter)

            return {
                'days_processed': len(target_dates),
                'trades_executed': trades_executed,
                'limit_up_skipped': limit_up_skipped,
                'limit_down_deferred': limit_down_deferred,
                'last_run_date': str(target_dates[-1].date()),
                'latest_market_date': str(all_dates[-1].date()),
                'message': f'已推进 {len(target_dates)} 个交易日，成交 {trades_executed} 笔',
            }
        except Exception as exc:
            _RUN_STATE['last_error'] = str(exc)
            raise
        finally:
            _RUN_STATE['running'] = False
            invalidate_summary_cache()


def reset_portfolio(
    *,
    board: str = DEFAULT_BOARD,
    strategy: str = DEFAULT_STRATEGY,
    initial_cash: float = DEFAULT_INITIAL_CASH,
    max_positions: int = DEFAULT_MAX_POSITIONS,
    position_pct: float = DEFAULT_POSITION_PCT,
    rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    rotation_top_n: int | None = None,
    regime_enabled: bool = True,
    force_flat_in_bear: bool = False,
    start_date: str | None = None,
    auto_backfill: bool = True,
    db: CNPaperDatabase | None = None,
    store: AStockDataStore | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """初始化或重置 A 股模拟盘账本，并可选自动回放推进至最新交易日。"""
    get_board_config(board)
    if strategy not in VALID_CN_STRATEGIES:
        raise ValueError(f'未知 A 股策略: {strategy}，可选: {", ".join(VALID_CN_STRATEGIES)}')
    if initial_cash < 10000:
        raise ValueError('A 股模拟盘初始资金建议不低于 ¥10,000（以覆盖 100 股整手买入）')
    if not (1 <= int(max_positions) <= 20):
        raise ValueError('最大持仓只数需在 1 ~ 20 之间')
    if not (0.05 <= float(position_pct) <= 1.0):
        raise ValueError('单仓目标比例需在 5% ~ 100% 之间')

    eff_rot_top_n = int(rotation_top_n if rotation_top_n is not None else max_positions)
    sdate = start_date or _default_start_date(45)

    pdb = db or CNPaperDatabase()
    account = pdb.reset_account(
        board=board,
        strategy=strategy,
        initial_cash=float(initial_cash),
        max_positions=int(max_positions),
        position_pct=float(position_pct),
        rebalance_days=max(1, int(rebalance_days)),
        rotation_top_n=max(1, eff_rot_top_n),
        regime_enabled=bool(regime_enabled),
        force_flat_in_bear=bool(force_flat_in_bear),
        start_date=sdate,
    )

    step_res = None
    if auto_backfill:
        step_res = step_to_latest(
            auto_update=False,
            db=pdb,
            store=store,
            preloaded_data=preloaded_data,
            preloaded_bench=preloaded_bench,
            preloaded_names=preloaded_names,
        )
    invalidate_summary_cache()
    return {'account': pdb.get_account() or account, 'step': step_res}


def get_summary(
    *,
    include_preview: bool = True,
    db: CNPaperDatabase | None = None,
    store: AStockDataStore | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """返回 A 股模拟盘完整总览（首次无账户时自动初始化并从近 45 天回放起跑）。"""
    pdb = db or CNPaperDatabase()
    account = pdb.get_account()
    if account is None:
        reset_portfolio(
            board=DEFAULT_BOARD,
            strategy=DEFAULT_STRATEGY,
            initial_cash=DEFAULT_INITIAL_CASH,
            max_positions=DEFAULT_MAX_POSITIONS,
            position_pct=DEFAULT_POSITION_PCT,
            rebalance_days=DEFAULT_REBALANCE_DAYS,
            rotation_top_n=DEFAULT_MAX_POSITIONS,
            regime_enabled=True,
            force_flat_in_bear=False,
            start_date=_default_start_date(45),
            auto_backfill=True,
            db=pdb,
            store=store,
            preloaded_data=preloaded_data,
            preloaded_bench=preloaded_bench,
            preloaded_names=preloaded_names,
        )
        account = pdb.get_account()

    board = account['board']
    strategy = account['strategy']
    bcfg = get_board_config(board)
    use_cache = (
        db is None
        and store is None
        and preloaded_data is None
        and preloaded_bench is None
        and preloaded_names is None
    )
    cache_key = None
    if use_cache:
        bench_last = AStockDataStore().peek_last_date(f'_idx_{bcfg["benchmark"]}')
        cache_key = (
            board,
            strategy,
            bench_last.isoformat() if bench_last else None,
            account.get('last_run_date'),
            account.get('updated_at'),
            bool(include_preview),
        )
        with _SUMMARY_LOCK:
            cached = _SUMMARY_CACHE.get(cache_key)
        if cached is not None:
            return {**cached, 'run_status': get_run_status()}

    positions_raw = pdb.get_positions()
    pos_map = {p['symbol']: dict(p) for p in positions_raw}

    ctx = _prepare_cn_context(
        board=board,
        strategy=strategy,
        start_date=account['start_date'],
        held_symbols=list(pos_map.keys()),
        store=store,
        preloaded_data=preloaded_data,
        preloaded_bench=preloaded_bench,
        preloaded_names=preloaded_names,
    )

    latest_date = ctx['all_dates'][-1]
    latest_date_str = str(latest_date.date())
    reg_state = str(ctx['regime_df'].loc[latest_date, 'state']) if latest_date in ctx['regime_df'].index else 'neutral'
    regime_enabled = bool(account['regime_enabled'])
    max_positions = int(account['max_positions'])

    cash = float(account['cash'])
    market_value = 0.0
    unrealized_pnl = 0.0
    enriched_positions: list[dict[str, Any]] = []

    for p in positions_raw:
        sym = p['symbol']
        df = ctx['stock_data'].get(sym)
        shares = int(p['shares'])
        avg_cost = float(p['avg_cost'])
        cur_price = _last_known_close(df, latest_date, avg_cost)
        mv = shares * cur_price
        pnl = (cur_price - avg_cost) * shares
        ret = (cur_price - avg_cost) / avg_cost if avg_cost > 0 else 0.0
        market_value += mv
        unrealized_pnl += pnl

        stop_price, stop_label, _, _ = _compute_stop_info(
            p, strategy, bcfg, reg_state, regime_enabled, max_positions
        )
        dist_to_stop = (cur_price - stop_price) / cur_price if cur_price > 0 else 0.0
        days_held = max(0, int((latest_date - pd.Timestamp(p['entry_date'])).days))
        # T+1 可卖状态：买入日期早于最新收盘日即可在次日（或当前最新日）卖出；当日新买为 T+1 锁仓
        t1_sellable = str(p['entry_date']) < latest_date_str
        suspended = df is None or latest_date not in df.index

        enriched_positions.append({
            'symbol': sym,
            'name': p.get('name') or ctx['names'].get(sym, sym),
            'shares': shares,
            'avg_cost': round(avg_cost, 2),
            'current_price': round(cur_price, 2),
            'market_value': round(mv, 2),
            'weight': 0.0,  # 后面按总净值回填
            'unrealized_pnl': round(pnl, 2),
            'return_pct': round(ret, 4),
            'entry_date': p['entry_date'],
            'days_held': days_held,
            'peak_price': round(max(float(p['peak_price']), cur_price), 2),
            'stop_price': stop_price,
            'stop_label': stop_label,
            'dist_to_stop': round(dist_to_stop, 4),
            't1_sellable': t1_sellable,
            'suspended': suspended,
            'pending_exit_reason': p.get('pending_exit_reason'),
        })

    net_liq = cash + market_value
    for item in enriched_positions:
        item['weight'] = round(item['market_value'] / net_liq, 4) if net_liq > 0 else 0.0

    initial_cash = float(account['initial_cash'])
    total_pnl = net_liq - initial_cash
    total_return = total_pnl / initial_cash if initial_cash > 0 else 0.0
    closed_stats = pdb.get_closed_stats()

    snapshots = pdb.get_snapshots(limit=5000)
    max_drawdown = 0.0
    bench_return = 0.0
    if snapshots:
        eq_s = pd.Series([float(s['net_liquidation']) for s in snapshots], dtype=float)
        roll_max = eq_s.cummax()
        max_drawdown = float(((eq_s / roll_max) - 1.0).min())
        bench_vals = [float(s['bench_close']) for s in snapshots if s.get('bench_close')]
        if len(bench_vals) >= 2 and bench_vals[0] > 0:
            bench_return = (bench_vals[-1] - bench_vals[0]) / bench_vals[0]

    # 下日候选信号预览
    next_day_preview = None
    if include_preview:
        plan = _evaluate_close_signals(
            latest_date, account, pos_map, ctx, int(account.get('eval_day_counter') or 0)
        )
        preview_sells = []
        for sym, reason in plan['sells'].items():
            pos_info = next((x for x in enriched_positions if x['symbol'] == sym), None)
            preview_sells.append({
                'symbol': sym,
                'name': pos_info['name'] if pos_info else ctx['names'].get(sym, sym),
                'shares': pos_info['shares'] if pos_info else 0,
                'current_price': pos_info['current_price'] if pos_info else 0.0,
                'return_pct': pos_info['return_pct'] if pos_info else 0.0,
                'reason': reason,
                'deferred': bool(pos_info and pos_info.get('pending_exit_reason')),
            })

        budget_per_pos = min(net_liq * float(account['position_pct']), max(cash, net_liq * float(account['position_pct'])))
        preview_buys = []
        for cand in plan['buys'][:10]:
            est_qty = round_cn_buy_shares(board, budget_per_pos, float(cand['close']))
            min_lot_cost = float(cand['close']) * int(bcfg['min_buy_shares'])
            preview_buys.append({
                **cand,
                'est_shares': int(est_qty),
                'min_lot_cost': round(min_lot_cost, 2),
                'affordable': est_qty > 0,
            })

        active_after_sells = max(0, len(enriched_positions) - len(preview_sells))
        slots_avail = max(0, int(plan['eff_max_pos']) - active_after_sells) if plan['allow_new'] else 0
        next_day_preview = {
            'signal_date': latest_date_str,
            'allow_new': bool(plan['allow_new']),
            'eff_max_pos': int(plan['eff_max_pos']),
            'slots_available': slots_avail,
            'block_reason': plan['block_reason'],
            'sells': preview_sells,
            'buys': preview_buys,
        }

    # 只读板块新鲜度
    freshness = None
    try:
        from web.services.cn_sync_svc import get_cn_freshness
        freshness = get_cn_freshness(board=board)
    except Exception:
        freshness = None

    result = {
        'account': {
            **account,
            'board_name': bcfg['name'],
            'benchmark': bcfg['benchmark'],
            'benchmark_name': bcfg['benchmark_name'],
            'strategy_label': _STRATEGY_LABELS.get(strategy, strategy),
            'min_buy_shares': int(bcfg['min_buy_shares']),
            'limit_pct': float(bcfg['limit_pct']),
            'universe_count': len(ctx['tradable_pool']),
            'latest_market_date': latest_date_str,
            'needs_step': bool(not account.get('last_run_date') or account['last_run_date'] < latest_date_str),
            'net_liquidation': round(net_liq, 2),
            'cash': round(cash, 2),
            'market_value': round(market_value, 2),
            'position_ratio': round(market_value / net_liq, 4) if net_liq > 0 else 0.0,
            'total_pnl': round(total_pnl, 2),
            'total_return': round(total_return, 4),
            'bench_return': round(bench_return, 4),
            'excess_return': round(total_return - bench_return, 4),
            'unrealized_pnl': round(unrealized_pnl, 2),
            'realized_pnl': closed_stats['realized_pnl'],
            'total_commission': closed_stats['total_commission'],
            'total_trades': closed_stats['total_trades'],
            'win_rate': closed_stats['win_rate'],
            'max_drawdown': round(max_drawdown, 4),
            'positions_count': len(enriched_positions),
        },
        'regime': ctx['latest_regime'],
        'positions': enriched_positions,
        'next_day_preview': next_day_preview,
        'freshness': freshness,
        'run_status': get_run_status(),
    }
    if use_cache and cache_key is not None:
        with _SUMMARY_LOCK:
            _SUMMARY_CACHE.clear()
            _SUMMARY_CACHE[cache_key] = result
    return result


def get_equity_curve(limit: int = 500, db: CNPaperDatabase | None = None) -> list[dict[str, Any]]:
    pdb = db or CNPaperDatabase()
    account = pdb.get_account()
    if account is None:
        return []
    snaps = pdb.get_snapshots(limit=limit)
    if not snaps:
        return []
    init_cash = float(account['initial_cash'])
    base_bench = next((float(s['bench_close']) for s in snaps if s.get('bench_close')), None)

    out: list[dict[str, Any]] = []
    for s in snaps:
        eq = float(s['net_liquidation'])
        ret = (eq - init_cash) / init_cash if init_cash > 0 else 0.0
        b_close = s.get('bench_close')
        b_ret = ((float(b_close) - base_bench) / base_bench) if (b_close and base_bench and base_bench > 0) else 0.0
        out.append({
            'date': s['snapshot_date'],
            'net_liquidation': round(eq, 2),
            'cash': round(float(s['cash']), 2),
            'market_value': round(float(s['market_value']), 2),
            'return_pct': round(ret, 4),
            'bench_return_pct': round(b_ret, 4),
            'bench_close': round(float(b_close), 2) if b_close is not None else None,
            'regime_state': s.get('regime_state'),
            'positions_count': int(s.get('positions_count') or 0),
        })
    return out


def get_trades(symbol: str | None = None, limit: int = 200, db: CNPaperDatabase | None = None) -> list[dict[str, Any]]:
    pdb = db or CNPaperDatabase()
    return pdb.get_trades(symbol=symbol, limit=limit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='A 股本地模拟盘命令行推进与重置工具')
    parser.add_argument('--step', action='store_true', help='按本地最新 A 股行情推进模拟盘')
    parser.add_argument('--no-update', action='store_true', help='纯本地推进（不联网补齐行情）')
    parser.add_argument('--reset', action='store_true', help='重置并初始化 A 股模拟盘')
    parser.add_argument('--board', default=DEFAULT_BOARD, choices=list(VALID_CN_BOARDS))
    parser.add_argument('--strategy', default=DEFAULT_STRATEGY, choices=list(VALID_CN_STRATEGIES))
    parser.add_argument('--initial-cash', type=float, default=DEFAULT_INITIAL_CASH)
    parser.add_argument('--max-positions', type=int, default=DEFAULT_MAX_POSITIONS)
    parser.add_argument('--position-pct', type=float, default=DEFAULT_POSITION_PCT)
    parser.add_argument('--start', default=None)
    parser.add_argument('--no-regime', action='store_true', help='关闭板块大盘温度风控')
    args = parser.parse_args(argv)

    if args.reset:
        res = reset_portfolio(
            board=args.board,
            strategy=args.strategy,
            initial_cash=args.initial_cash,
            max_positions=args.max_positions,
            position_pct=args.position_pct,
            regime_enabled=not args.no_regime,
            start_date=args.start,
            auto_backfill=True,
        )
        step_info = res.get('step') or {}
        print(f'[A股模拟盘] 重置完成：{args.board}/{args.strategy} ¥{args.initial_cash:,.0f} | {step_info.get("message", "")}', flush=True)
        return 0

    if args.step:
        res = step_to_latest(auto_update=False)
        summary = get_summary(include_preview=False)
        acc = summary['account']
        print(
            f'[A股模拟盘] {res["message"]} | 板块={acc["board_name"]}({acc["strategy_label"]}) | '
            f'净值=¥{acc["net_liquidation"]:,.2f} ({acc["total_return"]:+.2%}) | '
            f'持仓={acc["positions_count"]}/{acc["max_positions"]} | 截止={acc["last_run_date"]}',
            flush=True,
        )
        return 0

    parser.print_help()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
