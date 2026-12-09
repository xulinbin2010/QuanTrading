"""A 股分板块回测引擎（严格拆池独立运行 · T+1 · 涨跌停 · 手数 · 税费 · 三级大盘温度）。"""
from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd

from core.cn_data_store import AStockDataStore, standardize_ohlcv_df
from core.cn_market import (
    calc_cn_commission,
    classify_cn_board,
    get_board_config,
    is_cn_tradable_code,
    is_limit_down_blocked,
    is_limit_up_blocked,
    round_cn_buy_shares,
)
from core.cn_regime import compute_cn_regime_series, effective_regime_limits
from core.cn_universe import get_cn_names, get_cn_tickers
from strategies.cn_rotation import compute_rotation_scores
from strategies.cn_rs_momentum import CNRsMomentumStrategy
from strategies.factors.atr import compute_atr

VALID_CN_STRATEGIES: tuple[str, ...] = ('cn_rs_momentum', 'cn_rotation')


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
    time_stop_days: int = 20,
    time_stop_min_return: float = 0.03,
    rs_period: int | None = None,
    breakout_proximity_pct: float = 0.05,
    vol_surge_ratio: float = 1.2,
    avoid_limit_up_pct: float | None = None,
    rebalance_days: int | None = None,
    rotation_top_n: int | None = None,
    regime_enabled: bool = True,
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
    """运行 A 股分板块回测，返回统一报告结构。"""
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
    eff_brake_pct = float(dflt['bear_brake_pct'])
    limit_pct = float(bcfg['limit_pct'])

    # ── 日期范围 ──
    if start:
        bt_start = pd.Timestamp(start)
        bt_end = pd.Timestamp(end) if end else pd.Timestamp.today()
    else:
        period_days = {'3mo': 63, '6mo': 126, '1y': 252, '2y': 504}
        bt_days = period_days.get(period, 252)
        bt_end = pd.Timestamp.today()
        bt_start = bt_end - timedelta(days=int(bt_days * 1.55))

    dl_start = (bt_start - timedelta(days=160)).strftime('%Y-%m-%d')
    dl_end = bt_end.strftime('%Y-%m-%d')

    # ── 加载基准与板块股票池 ──
    store = AStockDataStore()
    if preloaded_bench is not None:
        bench_df = standardize_ohlcv_df(preloaded_bench)
        bench_df = bench_df[(bench_df.index >= pd.Timestamp(dl_start)) & (bench_df.index <= bt_end)]
    else:
        bench_df = store.get_index(bcfg['benchmark'], start=dl_start, end=dl_end, auto_update=False)

    if bench_df is None or bench_df.empty or len(bench_df) < 65:
        raise RuntimeError(f'{bcfg["benchmark_name"]} ({bcfg["benchmark"]}) 行情不足，请先点击「检查补齐」同步数据')

    names = preloaded_names if preloaded_names is not None else get_cn_names(local_only=True)

    if preloaded_data is not None:
        raw_data = {k: standardize_ohlcv_df(v) for k, v in preloaded_data.items()}
    else:
        tickers = get_cn_tickers(board, local_only=True)
        raw_data = store.get(tickers, start=dl_start, end=dl_end, min_rows=65, auto_update=False)

    # 严格拆池隔离：只保留归属当前板块且非 ST/非指数的可交易标的
    stock_data: dict[str, pd.DataFrame] = {}
    for code, df in raw_data.items():
        if classify_cn_board(code) != board:
            continue
        if not is_cn_tradable_code(code, names.get(code)):
            continue
        if df is not None and len(df) >= 65:
            stock_data[code] = df

    if not stock_data:
        raise RuntimeError(f'{bcfg["name"]} 本地可用行情为空，请先同步数据')

    bench_close = bench_df['close'].astype(float)
    all_dates = bench_df.index
    if start:
        bt_start_idx = max(63, int(all_dates.searchsorted(bt_start)))
    else:
        bt_days = {'3mo': 63, '6mo': 126, '1y': 252, '2y': 504}.get(period, 252)
        bt_start_idx = max(63, len(all_dates) - bt_days)

    if bt_start_idx >= len(all_dates) - 1:
        raise RuntimeError('回测有效交易日不足，请扩大日期范围或先补齐数据')

    # ── 预计算策略信号、ATR 与大盘温度 ──
    signals: dict[str, pd.DataFrame] = {}
    atr_series: dict[str, pd.Series] = {}

    if strategy == 'cn_rs_momentum':
        strat = CNRsMomentumStrategy(
            rs_period=eff_rs_period,
            breakout_proximity_pct=breakout_proximity_pct,
            vol_surge_ratio=vol_surge_ratio,
            avoid_limit_up_pct=eff_avoid_lup,
        )
        strat.set_benchmark(bench_close)
        for code, df in stock_data.items():
            try:
                signals[code] = strat.generate_signals(df)
            except Exception:
                pass

    for code, df in stock_data.items():
        try:
            atr_series[code] = compute_atr(df.copy())['atr14']
        except Exception:
            pass

    close_cols = {c: df['close'] for c, df in stock_data.items() if len(df) >= 60}
    if close_cols:
        close_mat = pd.DataFrame(close_cols).reindex(all_dates).ffill()
        breadth_series = (close_mat > close_mat.rolling(60).mean()).mean(axis=1)
    else:
        breadth_series = pd.Series(0.5, index=all_dates)

    regime_df = compute_cn_regime_series(
        bench_close,
        breadth_series=breadth_series,
        bear_brake_pct=eff_brake_pct,
        breadth_override_pct=breadth_override_pct,
    )

    # ── 逐日模拟 ──
    cash = float(initial_cash)
    positions: dict[str, dict[str, Any]] = {}
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    daily_holdings: list[dict[str, Any]] = []
    pending_sells: dict[str, str] = {}
    pending_buys: list[dict[str, Any]] = []

    total_commission = 0.0
    limit_up_skipped = 0
    limit_down_deferred = 0
    suspended_deferred = 0
    regime_counts = {'bull': 0, 'neutral': 0, 'bear': 0}

    bench_base = float(bench_close.iloc[bt_start_idx])
    eval_day_counter = 0

    for i in range(bt_start_idx, len(all_dates)):
        cur_date = all_dates[i]
        prev_date = all_dates[i - 1]
        reg_state = str(regime_df.loc[cur_date, 'state']) if cur_date in regime_df.index else 'neutral'
        regime_counts[reg_state] = regime_counts.get(reg_state, 0) + 1

        # ── 1. 开盘执行昨日 pending_sells（T+1 锁仓 + 停牌/一字跌停顺延）──
        for code in list(pending_sells.keys()):
            reason = pending_sells[code]
            if code not in positions:
                pending_sells.pop(code, None)
                continue
            pos = positions[code]
            # T+1 制度：当日买入的股份不可当日卖出
            if pos['entry_date'] == cur_date:
                continue
            df = stock_data.get(code)
            if df is None or cur_date not in df.index:
                suspended_deferred += 1
                continue
            loc = df.index.get_loc(cur_date)
            row = df.iloc[loc]
            prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else float(row['open'])
            open_p = float(row['open'])
            high_p = float(row['high'])
            low_p = float(row['low'])
            if is_limit_down_blocked(open_p, high_p, low_p, prev_close, limit_pct):
                limit_down_deferred += 1
                continue

            positions.pop(code)
            pending_sells.pop(code, None)
            comm = calc_cn_commission(pos['qty'], open_p, is_sell=True, comm_rate=comm_rate, min_comm=min_comm, stamp_tax=stamp_tax)
            cash += pos['qty'] * open_p - comm
            total_commission += comm
            pnl = pos['qty'] * open_p - comm - pos['qty'] * pos['entry_price'] - pos['commission']
            ret = (open_p - pos['entry_price']) / pos['entry_price']
            trades.append({
                'symbol': code,
                'name': names.get(code, code),
                'entry_date': str(pos['entry_date'].date()),
                'exit_date': str(cur_date.date()),
                'entry_price': round(pos['entry_price'], 2),
                'exit_price': round(open_p, 2),
                'qty': int(pos['qty']),
                'pnl': round(pnl, 2),
                'return': round(ret, 6),
                'days_held': int((cur_date - pos['entry_date']).days),
                'exit_reason': reason,
                'commission': round(comm + pos['commission'], 2),
            })

        # ── 2. 开盘执行昨日 pending_buys（涨停跳过顺延 + 滑点保护 + 手数）──
        if pending_buys:
            if not regime_enabled:
                eff_max_pos, allow_new = eff_max_pos_cfg, True
            else:
                eff_max_pos, _, allow_new = effective_regime_limits(reg_state, eff_max_pos_cfg, eff_trail_pct)
            if strategy == 'cn_rotation':
                eff_max_pos = max(1, min(eff_max_pos, eff_rot_top_n)) if allow_new else 0
            if allow_new and eff_max_pos > len(positions):
                open_nav = cash
                for s, p in positions.items():
                    sdf = stock_data.get(s)
                    px = float(sdf.loc[cur_date, 'open']) if (sdf is not None and cur_date in sdf.index) else p['last_close']
                    open_nav += p['qty'] * px
                slots = eff_max_pos - len(positions)
                executed = 0
                for cand in pending_buys:
                    if executed >= slots:
                        break
                    code = cand['symbol']
                    if code in positions:
                        continue
                    df = stock_data.get(code)
                    if df is None or cur_date not in df.index:
                        continue
                    loc = df.index.get_loc(cur_date)
                    row = df.iloc[loc]
                    open_p = float(row['open'])
                    high_p = float(row['high'])
                    low_p = float(row['low'])
                    prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else open_p
                    if is_limit_up_blocked(open_p, high_p, low_p, prev_close, limit_pct):
                        limit_up_skipped += 1
                        continue
                    if prev_close > 0 and open_p > prev_close * (1.0 + max_entry_slippage):
                        continue
                    budget = min(open_nav * eff_pos_pct, cash * 0.995)
                    qty = round_cn_buy_shares(board, budget, open_p)
                    if qty <= 0:
                        continue
                    comm = calc_cn_commission(qty, open_p, is_sell=False, comm_rate=comm_rate, min_comm=min_comm, stamp_tax=stamp_tax)
                    cost = qty * open_p + comm
                    if cost > cash:
                        qty = round_cn_buy_shares(board, max(0.0, cash - min_comm - 20.0), open_p)
                        if qty <= 0:
                            continue
                        comm = calc_cn_commission(qty, open_p, is_sell=False, comm_rate=comm_rate, min_comm=min_comm, stamp_tax=stamp_tax)
                        cost = qty * open_p + comm
                        if cost > cash:
                            continue
                    cash -= cost
                    total_commission += comm
                    atr_val = None
                    if code in atr_series and prev_date in atr_series[code].index:
                        av = atr_series[code].loc[prev_date]
                        if pd.notna(av) and float(av) > 0:
                            atr_val = float(av)
                    positions[code] = {
                        'qty': int(qty),
                        'entry_price': open_p,
                        'entry_date': cur_date,
                        'commission': comm,
                        'peak_price': max(open_p, float(row['close'])),
                        'last_close': float(row['close']),
                        'atr_at_entry': atr_val,
                    }
                    executed += 1
        pending_buys = []

        # ── 3. 更新当日收盘持仓估值 ──
        port_mv = 0.0
        snap_holdings: list[dict[str, Any]] = []
        for code, pos in positions.items():
            df = stock_data.get(code)
            if df is not None and cur_date in df.index:
                close_p = float(df.loc[cur_date, 'close'])
                pos['last_close'] = close_p
            else:
                close_p = float(pos['last_close'])
            pos['peak_price'] = max(float(pos['peak_price']), close_p)
            mv = pos['qty'] * close_p
            port_mv += mv
            if daily:
                snap_holdings.append({
                    'symbol': code,
                    'name': names.get(code, code),
                    'qty': int(pos['qty']),
                    'close': round(close_p, 2),
                    'return': round((close_p - pos['entry_price']) / pos['entry_price'], 4),
                    'market_value': round(mv, 2),
                })

        equity = cash + port_mv
        bench_eq = float(initial_cash) * (float(bench_close.loc[cur_date]) / bench_base)
        equity_curve.append({
            'date': str(cur_date.date()),
            'equity': round(equity, 2),
            'bench_equity': round(bench_eq, 2),
            'regime': reg_state,
        })
        if daily:
            daily_holdings.append({
                'date': str(cur_date.date()),
                'equity': round(equity, 2),
                'regime': reg_state,
                'holdings': snap_holdings,
            })

        # 最后一个交易日无需再生成次日信号
        if i == len(all_dates) - 1:
            break

        # ── 4. 收盘生成次日信号（绝无前瞻）──
        if not regime_enabled:
            eff_max_pos, eff_trail_limit, allow_new = eff_max_pos_cfg, eff_trail_pct, True
        else:
            eff_max_pos, eff_trail_limit, allow_new = effective_regime_limits(reg_state, eff_max_pos_cfg, eff_trail_pct)

        if regime_enabled and force_flat_in_bear and reg_state == 'bear':
            for code in list(positions.keys()):
                if code not in pending_sells:
                    pending_sells[code] = '弱市清仓'
            eval_day_counter += 1
            continue

        # 持仓止损检查（两套策略均保留硬止损）
        for code, pos in positions.items():
            if code in pending_sells:
                continue
            df = stock_data.get(code)
            if df is None or cur_date not in df.index:
                continue
            close_p = float(df.loc[cur_date, 'close'])
            ret = (close_p - pos['entry_price']) / pos['entry_price']
            peak_p = float(pos['peak_price'])
            peak_ret = (peak_p - pos['entry_price']) / pos['entry_price']
            trail_ret = (close_p - peak_p) / peak_p if peak_p > 0 else 0.0

            atr_val = pos.get('atr_at_entry')
            if atr_val and atr_val > 0:
                hard_line = max(eff_atr_floor, -(eff_atr_mult * atr_val / pos['entry_price']))
            else:
                hard_line = eff_stop_loss

            if ret <= hard_line:
                pending_sells[code] = '硬止损'
                continue

            if strategy == 'cn_rs_momentum':
                if peak_ret >= eff_trail_act and trail_ret <= eff_trail_limit:
                    pending_sells[code] = '移动止盈'
                    continue
                days_held = int((cur_date - pos['entry_date']).days)
                if time_stop_days > 0 and days_held >= time_stop_days and ret < time_stop_min_return:
                    pending_sells[code] = '时间止损'
                    continue

        if strategy == 'cn_rs_momentum':
            active_count = sum(1 for c in positions if c not in pending_sells)
            if allow_new and active_count < eff_max_pos:
                cands: list[dict[str, Any]] = []
                for code, sig_df in signals.items():
                    if code in positions or cur_date not in sig_df.index:
                        continue
                    row = sig_df.loc[cur_date]
                    if int(row['signal']) == 1:
                        cands.append({
                            'symbol': code,
                            'rs_score': float(row['rs_score']),
                        })
                cands.sort(key=lambda x: x['rs_score'], reverse=True)
                pending_buys = cands
        else:
            # cn_rotation：按 rebalance_days 周期换仓
            if eval_day_counter % max(1, eff_rebalance) == 0:
                rot_top = max(1, min(eff_rot_top_n, eff_max_pos)) if allow_new else 0
                if rot_top > 0:
                    ranked = compute_rotation_scores(
                        stock_data,
                        bench_close,
                        cur_date,
                        avoid_limit_up_pct=eff_avoid_lup,
                        names=names,
                    )
                    eligible = [r for r in ranked if not r['near_limit_up']]
                    target_syms = [r['symbol'] for r in eligible[:rot_top]]
                    target_set = set(target_syms)
                    for code in list(positions.keys()):
                        if code not in target_set and code not in pending_sells:
                            pending_sells[code] = '轮动调出'
                    pending_buys = [{'symbol': s, 'rs_score': 0.0} for s in target_syms if s not in positions]

        eval_day_counter += 1

    # ── 汇总统计 ──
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
    for code, pos in positions.items():
        cur_p = float(pos['last_close'])
        open_positions.append({
            'symbol': code,
            'name': names.get(code, code),
            'qty': int(pos['qty']),
            'entry_date': str(pos['entry_date'].date()),
            'entry_price': round(pos['entry_price'], 2),
            'current_price': round(cur_p, 2),
            'return': round((cur_p - pos['entry_price']) / pos['entry_price'], 4),
            'market_value': round(pos['qty'] * cur_p, 2),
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
            'regime_enabled': bool(regime_enabled),
            'breadth_override_pct': float(breadth_override_pct) if breadth_override_pct is not None else None,
            'force_flat_in_bear': bool(force_flat_in_bear),
            'universe_count': len(stock_data),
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
