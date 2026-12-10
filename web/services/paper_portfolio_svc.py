"""本地模拟盘引擎（Paper Portfolio Service，零 IB 依赖）。

运行纯客观美股量化策略：
  - rs_momentum：RS 相对强度动量（统一客观严格单路，默认 sp500+ndx）+ 全套风控止损

设计原则：
  - 严格 T-1 收盘生成信号 → T 日开盘模拟撮合 → T 日收盘估值落盘，绝无前瞻偏差
  - 按交易日增量推进且幂等：已推进的交易日不会重复下单
  - 独立持久化到 data/quantrading.db 的 paper_* 表，不触碰原 IB orders / account_snapshots
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from core.data_store import DataStore
from core.market_regime import compute_mss_series
from core.paper_db import PaperDatabase
from core.universe import get_stock_info, get_tickers, is_non_tradable_symbol
from strategies.factors.atr import compute_atr
from strategies.rs_momentum import RSMomentum
from tests.backtest_rs import calc_commission

_logger = logging.getLogger(__name__)
_STEP_LOCK = threading.Lock()
_RUN_STATE: dict[str, Any] = {'running': False, 'last_error': None}
_PREVIEW_LOCK = threading.Lock()
_PREVIEW_CACHE: dict[tuple, list[dict]] = {}


def invalidate_preview_cache() -> None:
    """清理下日候选信号预览缓存（数据补齐/推进/重置后调用）。"""
    with _PREVIEW_LOCK:
        _PREVIEW_CACHE.clear()

VALID_STRATEGIES = ('rs_momentum',)
VALID_POOL_MODES = ('strict',)


def get_run_status() -> dict:
    return dict(_RUN_STATE)


def _default_start_date(days_back: int = 45) -> str:
    return (date.today() - timedelta(days=days_back)).strftime('%Y-%m-%d')


def _get_rs_params_from_db() -> dict:
    try:
        from web.services.factor_svc import get_factor_params_from_db
        return get_factor_params_from_db('rs_score')
    except Exception:
        return {}


def _is_symbol_allowed(sym: str, info_map: dict[str, dict]) -> bool:
    info = info_map.get(sym, {})
    cap = info.get('market_cap_b')
    ind = (info.get('industry') or '').lower()
    if cap is not None:
        if config.MIN_CAP_B is not None and cap < config.MIN_CAP_B:
            return False
        if config.MAX_CAP_B is not None and cap > config.MAX_CAP_B:
            return False
    deny_set = {d.lower() for d in (config.DENY_INDUSTRIES or [])}
    if deny_set and any(d in ind for d in deny_set):
        return False
    if getattr(config, 'FUND_FILTER_ENABLED', False):
        roe = info.get('roe')
        de = info.get('debt_to_equity')
        rev = info.get('revenue_growth')
        if roe is not None and roe < config.FUND_MIN_ROE:
            return False
        if de is not None and de > config.FUND_MAX_DE:
            return False
        if rev is not None and rev < config.FUND_MIN_REV_GROWTH:
            return False
    return True


def _prepare_rs_context(
    universe: str,
    pool_mode: str,
    start_date: str,
    held_symbols: list[str],
    auto_update: bool,
) -> dict[str, Any]:
    """预加载行情与逐日信号，供 RS 模拟盘步进与信号预览共用（统一客观严格单路）。"""
    local_only = not auto_update
    tickers = get_tickers(universe, local_only=local_only)
    all_syms = list(dict.fromkeys(tickers + list(held_symbols) + ['SPY', '^VIX']))

    dl_start = (pd.Timestamp(start_date) - timedelta(days=400)).strftime('%Y-%m-%d')
    dl_end = date.today().strftime('%Y-%m-%d')
    store = DataStore()
    all_data = store.get(all_syms, start=dl_start, end=dl_end, min_rows=40, auto_update=auto_update)

    spy_df = all_data.get('SPY')
    if spy_df is None or len(spy_df) < 65:
        raise RuntimeError('SPY 数据不足，无法运行 RS 动量模拟盘')

    spy_close = spy_df['close']
    stock_data = {
        s: df for s, df in all_data.items()
        if s != 'SPY' and not is_non_tradable_symbol(s)
    }

    rs_p = _get_rs_params_from_db()
    common_kw = dict(
        rs_period=int(rs_p.get('period', 63)),
        rs_weights=str(rs_p.get('weights', '') or ''),
        vol_shrink_ratio=config.VOL_SHRINK_RATIO,
        breakout_proximity_pct=0.05,
    )

    signals: dict[str, pd.DataFrame] = {}
    strat = RSMomentum(**common_kw)
    strat.set_spy(spy_close)
    for sym, df in stock_data.items():
        try:
            signals[sym] = strat.generate_signals(df)
        except Exception:
            pass

    atr_series: dict[str, pd.Series] = {}
    for sym, df in stock_data.items():
        try:
            atr_series[sym] = compute_atr(df.copy())['atr14']
        except Exception:
            pass

    vix_df = all_data.get('^VIX')
    vix_close_series = vix_df['close'] if (vix_df is not None and len(vix_df) > 0) else pd.Series(dtype=float)

    close_cols = {s: df['close'] for s, df in stock_data.items() if len(df) >= 201}
    if close_cols:
        close_mat = pd.DataFrame(close_cols)
        breadth_series = (close_mat > close_mat.rolling(200).mean()).mean(axis=1)
    else:
        breadth_series = pd.Series(dtype=float)

    mss_series = compute_mss_series(spy_close, vix_close_series, breadth_series)
    spy_rolling_ret = spy_close.pct_change(periods=config.SPY_BRAKE_PERIOD)

    info_syms = list(stock_data.keys())
    info_map = get_stock_info(info_syms, local_only=local_only) if info_syms else {}
    sector_map = {s: (info_map.get(s, {}).get('sector') or 'Unknown') for s in stock_data}
    industry_map = {s: info_map.get(s, {}).get('industry') for s in stock_data}
    allowed_map = {s: _is_symbol_allowed(s, info_map) for s in stock_data}

    return {
        'spy_df': spy_df,
        'spy_close': spy_close,
        'stock_data': stock_data,
        'signals': signals,
        'atr_series': atr_series,
        'vix_close_series': vix_close_series,
        'breadth_series': breadth_series,
        'mss_series': mss_series,
        'spy_rolling_ret': spy_rolling_ret,
        'sector_map': sector_map,
        'industry_map': industry_map,
        'allowed_map': allowed_map,
    }


def _mss_regime_params(ctx: dict[str, Any], eval_date: pd.Timestamp) -> tuple[int, float, float]:
    mss_val = float(ctx['mss_series'].get(eval_date, 0.0))
    bull_thr = getattr(config, 'MSS_BULL_THRESHOLD', 0.5)
    bear_thr = getattr(config, 'MSS_BEAR_THRESHOLD', 0.0)
    if mss_val >= bull_thr:
        eff_max_pos = getattr(config, 'MSS_BULL_MAX_POS', 8)
        eff_trail_act = getattr(config, 'MSS_BULL_TRAIL_ACTIVATE', 0.15)
        eff_trail_pct = getattr(config, 'MSS_BULL_TRAIL_PCT', -0.10)
    elif mss_val < bear_thr:
        eff_max_pos = getattr(config, 'MSS_BEAR_MAX_POS', 4)
        eff_trail_act = getattr(config, 'MSS_BEAR_TRAIL_ACTIVATE', 0.06)
        eff_trail_pct = getattr(config, 'MSS_BEAR_TRAIL_PCT', -0.06)
    else:
        eff_max_pos = config.MAX_POSITIONS
        eff_trail_act = config.TRAIL_STOP_ACTIVATE_PCT
        eff_trail_pct = config.TRAIL_STOP_PCT

    breadth_val = ctx['breadth_series'].get(eval_date)
    if breadth_val is not None and pd.notna(breadth_val) and float(breadth_val) < config.BREADTH_MIN_PCT:
        eff_max_pos = min(eff_max_pos, config.BREADTH_MAX_POS)
    return int(eff_max_pos), float(eff_trail_act), float(eff_trail_pct)


def _check_rs_sell_signal(
    sym: str,
    pos: dict,
    eval_date: pd.Timestamp,
    ctx: dict[str, Any],
    eff_trail_act: float,
    eff_trail_pct: float,
) -> str | None:
    df = ctx['stock_data'].get(sym)
    if df is None or eval_date not in df.index:
        return None
    close_p = float(df.loc[eval_date, 'close'])
    avg_cost = float(pos['avg_cost'])
    if avg_cost <= 0:
        return None
    ret = (close_p - avg_cost) / avg_cost
    peak_price = max(float(pos['peak_price']), close_p)

    atr14 = pos.get('atr_at_entry')
    if atr14 is not None and atr14 > 0:
        stop_line = max(config.ATR_STOP_FLOOR, -(config.ATR_STOP_MULTIPLIER * atr14 / avg_cost))
    else:
        stop_line = config.STOP_LOSS_PCT
    if ret <= stop_line:
        return '止损'

    peak_ret = (peak_price - avg_cost) / avg_cost
    trail_ret = (close_p - peak_price) / peak_price if peak_price > 0 else 0.0
    t1_thr = getattr(config, 'TRAIL_STOP_TIER1_THRESHOLD', 0.20)
    t2_thr = getattr(config, 'TRAIL_STOP_TIER2_THRESHOLD', 0.35)
    t1_pct = getattr(config, 'TRAIL_STOP_TIER1_PCT', -0.06)
    t2_pct = getattr(config, 'TRAIL_STOP_TIER2_PCT', -0.04)
    if peak_ret >= t2_thr:
        trail_trigger = t2_pct
    elif peak_ret >= t1_thr:
        trail_trigger = t1_pct
    else:
        trail_trigger = eff_trail_pct

    if peak_ret >= eff_trail_act and trail_ret <= trail_trigger:
        return '移动止损'

    entry_ts = pd.Timestamp(pos['entry_date'])
    days_held = (eval_date - entry_ts).days
    if config.TIME_STOP_DAYS > 0 and days_held >= config.TIME_STOP_DAYS and ret < config.TIME_STOP_MIN_RETURN:
        return '时间止损'

    sig_df = ctx['signals'].get(sym)
    if sig_df is not None and eval_date in sig_df.index:
        sig_row = sig_df.loc[eval_date]
        if sig_row['signal'] == -1:
            return '量价背离'
        if (
            getattr(config, 'RS_DECAY_ENABLED', True)
            and ret >= getattr(config, 'RS_DECAY_MIN_PROFIT', 0.10)
            and float(sig_row.get('rs_score', 0.0)) < getattr(config, 'RS_DECAY_THRESHOLD', -0.03)
        ):
            return 'RS衰退'
    return None


def _pick_rs_buy_candidates(
    eval_date: pd.Timestamp,
    positions: dict[str, dict],
    selling_syms: set[str],
    ctx: dict[str, Any],
    eff_max_pos: int,
) -> list[dict]:
    """在 eval_date 收盘数据上计算下一交易日开盘待买候选列表。"""
    spy_ret = ctx['spy_rolling_ret'].get(eval_date)
    if spy_ret is not None and pd.notna(spy_ret) and float(spy_ret) <= config.SPY_BRAKE_PCT:
        return []
    vix_val = ctx['vix_close_series'].get(eval_date)
    if vix_val is not None and pd.notna(vix_val) and float(vix_val) >= config.VIX_BRAKE_LEVEL:
        return []

    active_held = {s: p for s, p in positions.items() if s not in selling_syms}
    free_slots = eff_max_pos - len(active_held)
    if free_slots <= 0:
        return []

    cands = []
    for sym, sig_df in ctx['signals'].items():
        if sym in active_held or sym in selling_syms or is_non_tradable_symbol(sym) or eval_date not in sig_df.index:
            continue
        if not ctx['allowed_map'].get(sym, False):
            continue
        row = sig_df.loc[eval_date]
        if row['signal'] == 1:
            vma = row['vol_ma20']
            vr = float(row['volume'] / vma) if (vma and vma > 0) else 0.0
            cands.append({
                'symbol': sym,
                'rs_score': float(row['rs_score']),
                'vol_ratio': vr,
                'sector': ctx['sector_map'].get(sym, 'Unknown'),
                'industry': ctx['industry_map'].get(sym),
                'pool': 'index_base',
                'close': float(ctx['stock_data'][sym].loc[eval_date, 'close']),
            })
    cands.sort(key=lambda x: x['rs_score'], reverse=True)
    sector_counts: dict[str, int] = {}
    for s in active_held:
        sec = ctx['sector_map'].get(s, 'Unknown')
        sector_counts[sec] = sector_counts.get(sec, 0) + 1
    selected = []
    for sig in cands:
        if len(selected) >= free_slots:
            break
        sec = sig['sector']
        if sector_counts.get(sec, 0) >= config.MAX_PER_SECTOR:
            continue
        selected.append(sig)
        sector_counts[sec] = sector_counts.get(sec, 0) + 1
    return selected


def _record_day_snapshot(
    db: PaperDatabase,
    trade_date: str,
    cash: float,
    positions: dict[str, dict],
    price_map: dict[str, pd.DataFrame],
    date_ts: pd.Timestamp,
    spy_close: pd.Series,
    realized_pnl: float,
) -> float:
    """用当日收盘价更新峰值并写 paper_snapshots，返回当日净值。"""
    mv = 0.0
    unrealized = 0.0
    for sym, pos in positions.items():
        df = price_map.get(sym)
        if df is not None and date_ts in df.index:
            close_p = float(df.loc[date_ts, 'close'])
        else:
            close_p = float(pos['avg_cost'])
        pos['peak_price'] = max(float(pos['peak_price']), close_p)
        mv += pos['shares'] * close_p
        unrealized += pos['shares'] * (close_p - pos['avg_cost'])

    net_liq = cash + mv
    spy_p = float(spy_close.loc[date_ts]) if date_ts in spy_close.index else None
    db.upsert_snapshot(
        snapshot_date=trade_date,
        net_liquidation=round(net_liq, 2),
        cash=round(cash, 2),
        market_value=round(mv, 2),
        unrealized_pnl=round(unrealized, 2),
        realized_pnl=round(realized_pnl, 2),
        spy_close=round(spy_p, 4) if spy_p is not None else None,
        positions_count=len(positions),
    )
    return net_liq


def _step_rs_momentum(
    db: PaperDatabase,
    account: dict,
    auto_update: bool,
) -> dict:
    positions = {p['symbol']: dict(p) for p in db.get_positions()}
    ctx = _prepare_rs_context(
        universe=account['universe'],
        pool_mode=account['pool_mode'],
        start_date=account['start_date'],
        held_symbols=list(positions.keys()),
        auto_update=auto_update,
    )
    all_dates = ctx['spy_df'].index
    last_run = account['last_run_date']
    start_ts = pd.Timestamp(account['start_date'])

    if last_run:
        target_dates = [d for d in all_dates if d > pd.Timestamp(last_run)]
    else:
        target_dates = [d for d in all_dates if d >= start_ts]

    if not target_dates:
        return {
            'advanced_days': 0,
            'last_run_date': last_run,
            'latest_market_date': str(all_dates[-1].date()),
            'trades_executed': 0,
        }

    cash = float(account['cash'])
    realized_pnl = float(db.get_closed_stats()['realized_pnl'])
    trades_executed = 0
    cash_reserve_pct = config.CASH_RESERVE_PCT

    for d in target_dates:
        idx = all_dates.get_loc(d)
        if idx <= 0:
            continue
        prev_d = all_dates[idx - 1]
        d_str = str(d.date())

        eff_max_pos, eff_trail_act, eff_trail_pct = _mss_regime_params(ctx, prev_d)

        # 1) 根据昨日(prev_d)收盘数据检查持有仓位的出场条件，今日(d)开盘成交
        sells: list[tuple[str, str]] = []
        for sym, pos in list(positions.items()):
            reason = _check_rs_sell_signal(sym, pos, prev_d, ctx, eff_trail_act, eff_trail_pct)
            if reason:
                sells.append((sym, reason))
        selling_syms = {s for s, _ in sells}

        # 2) 根据昨日(prev_d)收盘数据挑选今日(d)开盘买入候选
        buys = _pick_rs_buy_candidates(prev_d, positions, selling_syms, ctx, eff_max_pos)

        # 3) 今日(d)开盘执行卖出
        for sym, reason in sells:
            df = ctx['stock_data'].get(sym)
            if df is None or d not in df.index:
                continue
            pos = positions.pop(sym)
            sell_p = float(df.loc[d, 'open'])
            shares = int(pos['shares'])
            comm = calc_commission(shares, sell_p, is_sell=True)
            buy_comm = calc_commission(shares, float(pos['avg_cost']), is_sell=False)
            proceeds = shares * sell_p - comm
            pnl = proceeds - shares * float(pos['avg_cost']) - buy_comm
            ret = (sell_p - float(pos['avg_cost'])) / float(pos['avg_cost']) if float(pos['avg_cost']) > 0 else 0.0
            cash += proceeds
            realized_pnl += pnl
            db.delete_position(sym)
            db.add_trade(
                trade_date=d_str, symbol=sym, action='SELL', shares=shares,
                price=round(sell_p, 4), commission=round(comm, 4),
                pnl=round(pnl, 2), ret=round(ret, 6), reason=reason,
                pool_name=pos.get('pool_name'),
            )
            trades_executed += 1

        # 4) 今日(d)开盘执行买入
        slots = eff_max_pos - len(positions)
        if buys and slots > 0:
            net_liq_open = cash + sum(
                p['shares'] * (
                    float(ctx['stock_data'][s].loc[d, 'open'])
                    if (s in ctx['stock_data'] and d in ctx['stock_data'][s].index)
                    else float(p['avg_cost'])
                )
                for s, p in positions.items()
            )
            min_cash = net_liq_open * cash_reserve_pct
            bought = 0
            for sig in buys:
                if bought >= slots:
                    break
                sym = sig['symbol']
                if sym in positions:
                    continue
                df = ctx['stock_data'].get(sym)
                if df is None or d not in df.index:
                    continue
                open_p = float(df.loc[d, 'open'])
                if open_p <= 0:
                    continue
                # OPG 限价保护（防跳空追高）
                if prev_d in df.index:
                    prev_close = float(df.loc[prev_d, 'close'])
                    if open_p > prev_close * (1.0 + config.MAX_ENTRY_SLIPPAGE):
                        continue

                atr_val = None
                if sym in ctx['atr_series'] and prev_d in ctx['atr_series'][sym].index:
                    v = ctx['atr_series'][sym].get(prev_d)
                    if v is not None and pd.notna(v) and float(v) > 0:
                        atr_val = float(v)

                qty_by_pct = int(net_liq_open * config.POSITION_PCT / open_p)
                if atr_val is not None:
                    stop_dist = config.ATR_STOP_MULTIPLIER * atr_val
                    qty_by_risk = int((net_liq_open * config.TARGET_RISK_PER_POS) / stop_dist) if stop_dist > 0 else qty_by_pct
                    qty = min(qty_by_risk, qty_by_pct) if qty_by_risk > 0 else qty_by_pct
                else:
                    qty = qty_by_pct

                comm = calc_commission(qty, open_p, is_sell=False)
                cost = qty * open_p + comm
                if qty <= 0 or cash - cost < min_cash:
                    continue

                cash -= cost
                new_pos = {
                    'symbol': sym,
                    'shares': qty,
                    'avg_cost': round(open_p, 4),
                    'entry_date': d_str,
                    'peak_price': open_p,
                    'atr_at_entry': round(atr_val, 4) if atr_val is not None else None,
                    'pool_name': sig.get('pool'),
                    'sector': ctx['sector_map'].get(sym, 'Unknown'),
                    'industry': ctx['industry_map'].get(sym),
                }
                positions[sym] = new_pos
                db.add_trade(
                    trade_date=d_str, symbol=sym, action='BUY', shares=qty,
                    price=round(open_p, 4), commission=round(comm, 4),
                    reason=f"RS={sig['rs_score']:+.2%}", pool_name=sig.get('pool'),
                )
                bought += 1
                trades_executed += 1

        # 5) 当日收盘更新峰值并记快照
        _record_day_snapshot(db, d_str, cash, positions, ctx['stock_data'], d, ctx['spy_close'], realized_pnl)

    for sym, pos in positions.items():
        db.upsert_position(**pos)
    last_date_str = str(target_dates[-1].date())
    db.update_account_state(cash=round(cash, 2), last_run_date=last_date_str)

    return {
        'advanced_days': len(target_dates),
        'last_run_date': last_date_str,
        'latest_market_date': str(all_dates[-1].date()),
        'trades_executed': trades_executed,
    }


def _step_locked(auto_update: bool = True, db_path: str | None = None) -> dict:
    db = PaperDatabase(db_path=db_path)
    try:
        account = db.ensure_account(start_date=_default_start_date(45))
        return _step_rs_momentum(db, account, auto_update=auto_update)
    finally:
        db.close()


def step_to_latest(auto_update: bool = True, db_path: str | None = None) -> dict:
    """将本地模拟盘推进到最新美股交易日（幂等，带互斥锁）。"""
    if not _STEP_LOCK.acquire(blocking=False):
        raise RuntimeError('模拟盘正在推进中，请稍候')
    _RUN_STATE['running'] = True
    _RUN_STATE['last_error'] = None
    try:
        return _step_locked(auto_update=auto_update, db_path=db_path)
    except Exception as e:
        _RUN_STATE['last_error'] = str(e)
        raise
    finally:
        _RUN_STATE['running'] = False
        _STEP_LOCK.release()
        invalidate_preview_cache()


def reset_portfolio(
    strategy: str = 'rs_momentum',
    initial_cash: float = 60000.0,
    start_date: str | None = None,
    pool_mode: str = 'strict',
    universe: str = 'sp500+ndx',
    top_n: int = 4,
    rebalance_days: int = 5,
    auto_backfill: bool = True,
    auto_update: bool = True,
    db_path: str | None = None,
) -> dict:
    """新建或重置本地模拟盘，并可选自动回补历史交易日至最新收盘日。"""
    if strategy not in VALID_STRATEGIES:
        raise ValueError(f'不支持的模拟盘策略：{strategy}')
    if pool_mode not in VALID_POOL_MODES:
        raise ValueError(f'不支持的池模式：{pool_mode}')
    if initial_cash <= 0:
        raise ValueError('初始资金必须大于 0')

    if not _STEP_LOCK.acquire(blocking=False):
        raise RuntimeError('模拟盘正在推进中，请稍后再重置')
    _RUN_STATE['running'] = True
    _RUN_STATE['last_error'] = None
    db = PaperDatabase(db_path=db_path)
    try:
        sdate = start_date or _default_start_date(45)
        db.reset_account(
            strategy=strategy,
            pool_mode=pool_mode,
            universe=universe,
            top_n=top_n,
            rebalance_days=rebalance_days,
            initial_cash=initial_cash,
            start_date=sdate,
        )
        step_res = None
        if auto_backfill:
            step_res = _step_locked(auto_update=auto_update, db_path=db_path)
        return {'account': db.get_account(), 'step': step_res}
    except Exception as e:
        _RUN_STATE['last_error'] = str(e)
        raise
    finally:
        db.close()
        _RUN_STATE['running'] = False
        _STEP_LOCK.release()
        invalidate_preview_cache()


def _estimate_stop_info(pos: dict, cur_price: float, strategy: str) -> tuple[float | None, float | None, str]:
    avg_cost = float(pos['avg_cost'])
    if avg_cost <= 0 or cur_price <= 0:
        return None, None, ''

    atr14 = pos.get('atr_at_entry')
    if atr14 is not None and atr14 > 0:
        hard_pct = max(config.ATR_STOP_FLOOR, -(config.ATR_STOP_MULTIPLIER * atr14 / avg_cost))
        hard_label = 'ATR止损'
    else:
        hard_pct = config.STOP_LOSS_PCT
        hard_label = '硬止损'
    stop_price = avg_cost * (1.0 + hard_pct)
    stop_type = hard_label

    peak = max(float(pos['peak_price']), cur_price)
    peak_ret = (peak - avg_cost) / avg_cost
    if peak_ret >= config.TRAIL_STOP_ACTIVATE_PCT:
        t1_thr = getattr(config, 'TRAIL_STOP_TIER1_THRESHOLD', 0.20)
        t2_thr = getattr(config, 'TRAIL_STOP_TIER2_THRESHOLD', 0.35)
        if peak_ret >= t2_thr:
            tr_pct = getattr(config, 'TRAIL_STOP_TIER2_PCT', -0.04)
        elif peak_ret >= t1_thr:
            tr_pct = getattr(config, 'TRAIL_STOP_TIER1_PCT', -0.06)
        else:
            tr_pct = config.TRAIL_STOP_PCT
        trail_price = peak * (1.0 + tr_pct)
        if trail_price > stop_price:
            stop_price = trail_price
            stop_type = '移动止损'

    dist_pct = (cur_price - stop_price) / cur_price
    return round(stop_price, 2), round(dist_pct, 4), stop_type


def _compute_next_signals_preview(account: dict, positions: list[dict]) -> list[dict]:
    """基于本地最新收盘价计算下一交易日候选信号预览（纯本地零网络 + 内存缓存）。"""
    try:
        store = DataStore()
        spy_last = store._peek_last_date(store.stocks_dir / 'SPY.parquet')
        held_syms = sorted(p['symbol'] for p in positions)
        cache_key = (
            account.get('universe'),
            account.get('pool_mode'),
            account.get('strategy'),
            spy_last.isoformat() if spy_last else None,
            account.get('last_run_date'),
            tuple(held_syms),
        )
        with _PREVIEW_LOCK:
            cached = _PREVIEW_CACHE.get(cache_key)
        if cached is not None:
            return [dict(item) for item in cached]

        ctx = _prepare_rs_context(
            universe=account['universe'],
            pool_mode=account['pool_mode'],
            start_date=account['start_date'],
            held_symbols=held_syms,
            auto_update=False,
        )
        eval_d = ctx['spy_df'].index[-1]
        eff_max_pos, _, _ = _mss_regime_params(ctx, eval_d)
        pos_map = {p['symbol']: p for p in positions}
        cands = _pick_rs_buy_candidates(eval_d, pos_map, set(), ctx, eff_max_pos)
        result = [
            {
                'symbol': c['symbol'],
                'score': round(float(c['rs_score']), 4),
                'score_label': f"RS {c['rs_score']:+.1%}",
                'close': round(float(c['close']), 2),
                'pool': c.get('pool'),
                'sector': c.get('sector'),
                'in_position': False,
            }
            for c in cands[:8]
        ]
        with _PREVIEW_LOCK:
            _PREVIEW_CACHE.clear()
            _PREVIEW_CACHE[cache_key] = result
        return [dict(item) for item in result]
    except Exception as e:
        _logger.debug(f'[PaperPortfolio] 预览信号生成跳过：{e}')
        return []


def get_summary(include_preview: bool = True, db_path: str | None = None) -> dict:
    """读取模拟盘最新状态与持仓详情（只读本地缓存，秒回）。"""
    db = PaperDatabase(db_path=db_path)
    try:
        account = db.ensure_account(start_date=_default_start_date(45))
        positions = db.get_positions()
        snapshots = db.get_snapshots(limit=1000)
        closed_stats = db.get_closed_stats()
    finally:
        db.close()

    syms = [p['symbol'] for p in positions]
    price_map: dict[str, pd.DataFrame] = {}
    if syms or not snapshots:
        try:
            store = DataStore()
            dl_start = (date.today() - timedelta(days=30)).strftime('%Y-%m-%d')
            price_map = store.get(
                list(dict.fromkeys(syms + ['SPY'])),
                start=dl_start,
                min_rows=1,
                auto_update=False,
                allow_stale=True,
            )
        except Exception:
            price_map = {}

    as_of_date = account.get('last_run_date')
    enriched_positions = []
    market_value = 0.0
    unrealized_pnl = 0.0

    for p in positions:
        sym = p['symbol']
        df = price_map.get(sym)
        if df is not None and len(df) > 0:
            cur_price = float(df['close'].iloc[-1])
            latest_d = str(df.index[-1].date())
            if not as_of_date or latest_d > as_of_date:
                as_of_date = latest_d
        else:
            cur_price = float(p['avg_cost'])

        shares = int(p['shares'])
        avg_cost = float(p['avg_cost'])
        mv = shares * cur_price
        pnl = shares * (cur_price - avg_cost)
        pnl_pct = (cur_price - avg_cost) / avg_cost if avg_cost > 0 else 0.0
        market_value += mv
        unrealized_pnl += pnl

        try:
            ref_d = pd.Timestamp(as_of_date) if as_of_date else pd.Timestamp.today()
            days_held = max(0, (ref_d - pd.Timestamp(p['entry_date'])).days)
        except Exception:
            days_held = 0

        stop_price, stop_dist_pct, stop_type = _estimate_stop_info(p, cur_price, account['strategy'])
        enriched_positions.append({
            **p,
            'cur_price': round(cur_price, 2),
            'market_value': round(mv, 2),
            'unrealized_pnl': round(pnl, 2),
            'unrealized_pnl_pct': round(pnl_pct, 4),
            'days_held': days_held,
            'stop_price': stop_price,
            'stop_dist_pct': stop_dist_pct,
            'stop_type': stop_type,
        })

    cash = float(account['cash'])
    net_liq = cash + market_value
    for item in enriched_positions:
        item['weight'] = round(item['market_value'] / net_liq, 4) if net_liq > 0 else 0.0

    initial_cash = float(account['initial_cash'])
    total_return = (net_liq - initial_cash) / initial_cash if initial_cash > 0 else 0.0

    spy_return = 0.0
    if len(snapshots) >= 2 and snapshots[0].get('spy_close') and snapshots[-1].get('spy_close'):
        s0 = float(snapshots[0]['spy_close'])
        s1 = float(snapshots[-1]['spy_close'])
        if s0 > 0:
            spy_return = (s1 - s0) / s0

    max_drawdown = 0.0
    if snapshots:
        eq_s = pd.Series([float(s['net_liquidation']) for s in snapshots])
        roll_max = eq_s.cummax()
        max_drawdown = float(((eq_s - roll_max) / roll_max).min())

    preview = _compute_next_signals_preview(account, positions) if include_preview else []

    return {
        'account': account,
        'running': _RUN_STATE['running'],
        'last_error': _RUN_STATE['last_error'],
        'metrics': {
            'net_liquidation': round(net_liq, 2),
            'cash': round(cash, 2),
            'market_value': round(market_value, 2),
            'cash_pct': round(cash / net_liq, 4) if net_liq > 0 else 1.0,
            'unrealized_pnl': round(unrealized_pnl, 2),
            'realized_pnl': closed_stats['realized_pnl'],
            'total_return': round(total_return, 4),
            'spy_return': round(spy_return, 4),
            'excess_return': round(total_return - spy_return, 4),
            'max_drawdown': round(max_drawdown, 4),
            'positions_count': len(enriched_positions),
            'total_trades': closed_stats['total_trades'],
            'win_rate': closed_stats['win_rate'],
            'total_commission': closed_stats['total_commission'],
            'as_of_date': as_of_date,
        },
        'positions': enriched_positions,
        'next_signals': preview,
    }


def get_equity_curve(limit: int = 500, db_path: str | None = None) -> list[dict]:
    db = PaperDatabase(db_path=db_path)
    try:
        account = db.ensure_account(start_date=_default_start_date(45))
        snaps = db.get_snapshots(limit=limit)
    finally:
        db.close()

    if not snaps:
        return []
    init_cash = float(account['initial_cash'])
    base_spy = next((float(s['spy_close']) for s in snaps if s.get('spy_close')), None)
    out = []
    for s in snaps:
        spy_eq = init_cash
        if base_spy and base_spy > 0 and s.get('spy_close'):
            spy_eq = init_cash * (float(s['spy_close']) / base_spy)
        out.append({
            'date': s['snapshot_date'],
            'equity': round(float(s['net_liquidation']), 2),
            'spy_equity': round(float(spy_eq), 2),
            'cash': round(float(s['cash']), 2),
            'market_value': round(float(s['market_value']), 2),
            'positions_count': int(s['positions_count']),
        })
    return out


def get_trades(symbol: str | None = None, limit: int = 200, db_path: str | None = None) -> list[dict]:
    db = PaperDatabase(db_path=db_path)
    try:
        db.ensure_account(start_date=_default_start_date(45))
        return db.get_trades(symbol=symbol, limit=limit)
    finally:
        db.close()


def get_paper_holdings_for_risk(db_path: str | None = None) -> tuple[list[str], dict[str, float]]:
    """返回本地模拟盘持仓及市值权重，供 risk_svc 计算组合相关性。"""
    summary = get_summary(include_preview=False, db_path=db_path)
    syms: list[str] = []
    weights: dict[str, float] = {}
    for p in summary.get('positions', []):
        mv = abs(float(p.get('market_value') or 0))
        if mv <= 0:
            continue
        s = p['symbol'].upper()
        syms.append(s)
        weights[s] = mv
    if not syms:
        return [], {}
    total = sum(weights.values())
    return syms, {s: weights[s] / total for s in syms}


def main():
    parser = argparse.ArgumentParser(description='本地模拟盘（Paper Portfolio）推进工具')
    parser.add_argument('--step', action='store_true', help='推进到最新美股交易日')
    parser.add_argument('--no-update', action='store_true', help='仅使用本地 Parquet 缓存，不联网更新')
    args = parser.parse_args()

    if args.step or True:
        res = step_to_latest(auto_update=not args.no_update)
        print(
            f"[PaperPortfolio] 推进 {res['advanced_days']} 个交易日，"
            f"成交 {res['trades_executed']} 笔，"
            f"最新日期 {res['last_run_date'] or res['latest_market_date']}"
        )


if __name__ == '__main__':
    main()
