"""
美股 RS 动量策略回测引擎 —— 与 core/cn_backtest.py 对称的纯核心回测模块。

用法：
  uv run python -m core.us_backtest --period 3mo          # 最近3个月
  uv run python -m core.us_backtest --period 6mo --top 20 # 最近6个月，最多持20只
"""
import argparse
from datetime import datetime, timedelta
import pandas as pd
import numpy as np
from core.engine import (
    BulletState,
    DailyPortfolioEngine,
    PortfolioState,
    build_us_context,
    calc_us_commission,
)
from core.universe import US_CORE_UNIVERSE, get_tickers, normalize_us_universe
from core.fmt import lj, rj
from strategies.registry import build_engine_bundle, snapshot_us_default_params
import config

# 注意：不在模块级缓存风控参数，run_backtest() 每次调用时从 config 实时读取，
# 确保 Web UI 修改系统配置后立即对回测生效。
# CLI 入口同样实时读取，行为一致。


def calc_commission(shares: int, price: float, is_sell: bool = False) -> float:
    """IBKR 阶梯定价（Tiered，美股），委托至统一引擎规则实现。"""
    return calc_us_commission(shares, price, is_sell=is_sell)


def compute_period_breakdown(
    equity_curve: list[dict],
    trades: list[dict],
    *,
    initial_cash: float | None = None,
    bt_start: str | None = None,
) -> dict:
    """将净值曲线与成交明细按自然年（单年内按季度）拆分，输出各阶段稳健性指标。"""
    pts = [p for p in (equity_curve or []) if p.get('date')]
    if bt_start:
        pts = [p for p in pts if str(p['date']) >= str(bt_start)]
    if len(pts) < 2:
        return {'granularity': 'year', 'rows': [], 'summary': None}

    years = sorted({str(p['date'])[:4] for p in pts})
    granularity = 'year' if len(years) >= 2 else 'quarter'

    def _bucket_key(date_str: str) -> str:
        if granularity == 'year':
            return date_str[:4]
        month = int(date_str[5:7])
        q = (month - 1) // 3 + 1
        return f'{date_str[:4]}-Q{q}'

    grouped: list[tuple[str, list[dict]]] = []
    bucket_map: dict[str, list[dict]] = {}
    for p in pts:
        k = _bucket_key(str(p['date']))
        if k not in bucket_map:
            bucket_map[k] = []
            grouped.append((k, bucket_map[k]))
        bucket_map[k].append(p)

    first_eq = float(initial_cash) if (initial_cash is not None and initial_cash > 0) else float(pts[0]['equity'])
    first_spy = float(initial_cash) if (initial_cash is not None and initial_cash > 0) else float(pts[0].get('spy_equity', first_eq))

    rows: list[dict] = []
    prev_eq = first_eq
    prev_spy = first_spy

    for idx, (label, bucket_pts) in enumerate(grouped):
        start_d = str(bucket_pts[0]['date'])
        end_d = str(bucket_pts[-1]['date'])
        end_eq = float(bucket_pts[-1]['equity'])
        end_spy = float(bucket_pts[-1].get('spy_equity', end_eq))

        base_eq = first_eq if idx == 0 else prev_eq
        base_spy = first_spy if idx == 0 else prev_spy
        strat_ret = (end_eq / base_eq - 1.0) if base_eq > 0 else 0.0
        spy_ret = (end_spy / base_spy - 1.0) if base_spy > 0 else 0.0
        excess_ret = strat_ret - spy_ret

        eq_vals = [float(p['equity']) for p in bucket_pts]
        dd_series = pd.Series([base_eq] + eq_vals if idx > 0 else eq_vals, dtype=float)
        roll_max = dd_series.cummax()
        max_dd = float(((dd_series - roll_max) / roll_max).min()) if len(dd_series) > 0 else 0.0

        ret_series = dd_series.pct_change().dropna()
        if len(bucket_pts) >= 5 and len(ret_series) >= 2 and float(ret_series.std()) > 0:
            sharpe: float | None = round(float(ret_series.mean() / ret_series.std() * np.sqrt(252)), 2)
        else:
            sharpe = None

        bucket_trades = [
            t for t in (trades or [])
            if t.get('exit_date') and start_d <= str(t['exit_date']) <= end_d
        ]
        n_trades = len(bucket_trades)
        wins_n = sum(1 for t in bucket_trades if float(t.get('pnl', 0.0)) > 0)
        win_rate = round(wins_n / n_trades, 4) if n_trades > 0 else None

        is_partial = (len(bucket_pts) < 200) if granularity == 'year' else (len(bucket_pts) < 45)
        rows.append({
            'label': label,
            'start_date': start_d,
            'end_date': end_d,
            'trading_days': len(bucket_pts),
            'is_partial': is_partial,
            'strategy_return': round(strat_ret, 6),
            'spy_return': round(spy_ret, 6),
            'excess_return': round(excess_ret, 6),
            'sharpe': sharpe,
            'max_drawdown': round(max_dd, 6),
            'trades': n_trades,
            'win_rate': win_rate,
        })
        prev_eq = end_eq
        prev_spy = end_spy

    n = len(rows)
    pos_ret = sum(1 for r in rows if r['strategy_return'] > 0)
    beat_spy = sum(1 for r in rows if r['excess_return'] > 0)
    valid_sharpes = [r['sharpe'] for r in rows if r['sharpe'] is not None]
    pos_sharpe = sum(1 for v in valid_sharpes if v > 0)
    best_row = max(rows, key=lambda r: r['strategy_return'])
    worst_row = min(rows, key=lambda r: r['strategy_return'])
    worst_dd = min(r['max_drawdown'] for r in rows)

    summary = {
        'total_periods': n,
        'positive_return_count': pos_ret,
        'positive_return_pct': round(pos_ret / n, 4),
        'beat_bench_count': beat_spy,
        'beat_bench_pct': round(beat_spy / n, 4),
        'positive_sharpe_count': pos_sharpe,
        'valid_sharpe_periods': len(valid_sharpes),
        'best_period': best_row['label'],
        'best_return': best_row['strategy_return'],
        'worst_period': worst_row['label'],
        'worst_return': worst_row['strategy_return'],
        'worst_period_dd': worst_dd,
    }
    return {'granularity': granularity, 'rows': rows, 'summary': summary}


def _parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--period',   default='1y', help='回测周期: 1mo/3mo/6mo/1y/2y/3y/5y')
    parser.add_argument('--top',      type=int, default=10)
    parser.add_argument('--start',    default=None, help='回测起始日期 YYYY-MM-DD')
    parser.add_argument('--end',      default=None, help='回测结束日期 YYYY-MM-DD')
    parser.add_argument('--daily',    action='store_true', help='打印每日持仓明细（默认关闭）')
    parser.add_argument('--min-cap',  type=float, default=config.MIN_CAP_B,
                        dest='min_cap_b', help=f'最小市值（十亿USD），默认 {config.MIN_CAP_B}B')
    parser.add_argument('--max-cap',  type=float, default=config.MAX_CAP_B,
                        dest='max_cap_b', help=f'最大市值（十亿USD），默认 {config.MAX_CAP_B}B')
    parser.add_argument('--deny-industry', nargs='+', default=config.DENY_INDUSTRIES,
                        dest='deny_industries', help='拒绝行业关键词（模糊匹配）')
    parser.add_argument('--pool-mode', default='strict', choices=['strict'],
                        dest='pool_mode',
                        help='统一客观严格单路（已移除 AI 优先池双路模式）')
    parser.add_argument('--exit-mode', default='legacy', choices=['legacy', 'simple'],
                        dest='exit_mode',
                        help='legacy=多层止损(默认,与基准表一致) / simple=-15%%硬止损+EMA21两日破位(对齐实盘)')
    return parser.parse_args()


def run_backtest(
    period: str = '1y',
    top: int = 10,
    start: str = None,
    end: str = None,
    universe: str = US_CORE_UNIVERSE,
    daily: bool = False,
    pool_mode: str = 'strict',          # 统一客观严格单路（保留参数兼容旧调用，固定走 strict）

    initial_cash: float = None,
    position_pct: float = None,
    auto_update: bool = False,          # 默认纯本地 Parquet 缓存读取（行情补齐收口至任务调度）

    min_cap_b: float = None,
    max_cap_b: float = None,
    deny_industries: list = None,
    factors: list = None,
    factor_params: dict = None,
    preloaded_data: dict = None,        # {symbol: DataFrame}，可选预加载数据，跳过磁盘 IO
    preloaded_info: dict = None,        # {symbol: info_dict}，可选预加载基本面
    breakout_proximity_pct: float = 0.05,
    exit_mode: str = 'legacy',
    strategy_id: str = 'rs_momentum',
    plugins: dict | None = None,
    # ── 可覆盖的止损参数（None = 使用 config 值，不写 DB）──────────
    stop_loss_pct=None,
    atr_stop_multiplier=None,
    atr_stop_floor=None,
    trail_stop_activate_pct=None,
    trail_stop_pct=None,
    trail_stop_tier1_threshold=None,
    trail_stop_tier1_pct=None,
    trail_stop_tier2_threshold=None,
    trail_stop_tier2_pct=None,
    rs_decay_enabled=None,
    rs_decay_threshold=None,
    rs_decay_min_profit=None,
    time_stop_days=None,
    time_stop_min_return=None,
) -> dict:
    """纯计算函数，委托至统一日线引擎（DailyPortfolioEngine），返回标准回测结果字典。"""
    del pool_mode
    universe = normalize_us_universe(universe)
    MAX_POSITIONS = top if top > 0 else config.MAX_POSITIONS
    INITIAL_CASH = float(initial_cash) if (initial_cash is not None and float(initial_cash) > 0) else float(config.INITIAL_CASH)

    if start:
        bt_start = pd.Timestamp(start)
        bt_end = pd.Timestamp(end) if end else pd.Timestamp.today()
    else:
        period_days = {
            '1mo': 21, '3mo': 63, '6mo': 126,
            '1y': 252, '2y': 504, '3y': 756, '5y': 1260,
        }
        bt_days = period_days.get(period, 252)
        bt_end = pd.Timestamp.today()
        bt_start = bt_end - timedelta(days=int(bt_days * 1.5))

    use_auto_update = bool(auto_update) and (preloaded_data is None)
    tickers = get_tickers(universe, local_only=(not use_auto_update))
    is_historical_end = bool(end and bt_end.strftime('%Y-%m-%d') < datetime.today().strftime('%Y-%m-%d'))
    ctx = build_us_context(
        universe=universe,
        start_date=bt_start.strftime('%Y-%m-%d'),
        end_date=bt_end.strftime('%Y-%m-%d'),
        tickers_override=tickers,
        auto_update=use_auto_update,
        preloaded_data=preloaded_data,
        preloaded_info=preloaded_info,
        compute_ema21=(exit_mode == 'simple'),
        lookback_days=260,
        local_only_info=(not use_auto_update) or is_historical_end or (preloaded_data is not None),
    )

    all_dates = ctx.all_dates
    if start:
        bt_start_idx = max(63, int(all_dates.searchsorted(bt_start)))
    else:
        bt_start_idx = max(63, len(all_dates) - bt_days)
    if bt_start_idx >= len(all_dates):
        bt_start_idx = max(0, len(all_dates) - 1)

    eff_strategy_id = 'dynamic_factor' if factors else (strategy_id or 'rs_momentum')
    eff_exit_mode = 'simple' if str(exit_mode or '').strip().lower() == 'simple' else 'legacy'
    overrides = {
        'max_positions': MAX_POSITIONS,
        'position_pct': float(position_pct) if (position_pct is not None and float(position_pct) > 0) else None,
        'breakout_proximity_pct': breakout_proximity_pct,
        'min_cap_b': min_cap_b if min_cap_b is not None else config.MIN_CAP_B,
        'max_cap_b': max_cap_b if max_cap_b is not None else config.MAX_CAP_B,
        'deny_industries': deny_industries if deny_industries is not None else config.DENY_INDUSTRIES,
        'factors': factors,
        'factor_params': factor_params,
        'stop_loss_pct': stop_loss_pct,
        'atr_stop_multiplier': atr_stop_multiplier,
        'atr_stop_floor': atr_stop_floor,
        'trail_stop_activate_pct': trail_stop_activate_pct,
        'trail_stop_pct': trail_stop_pct,
        'trail_stop_tier1_threshold': trail_stop_tier1_threshold,
        'trail_stop_tier1_pct': trail_stop_tier1_pct,
        'trail_stop_tier2_threshold': trail_stop_tier2_threshold,
        'trail_stop_tier2_pct': trail_stop_tier2_pct,
        'rs_decay_enabled': rs_decay_enabled,
        'rs_decay_threshold': rs_decay_threshold,
        'rs_decay_min_profit': rs_decay_min_profit,
        'time_stop_days': time_stop_days,
        'time_stop_min_return': time_stop_min_return,
    }
    params = snapshot_us_default_params(overrides)
    plug_cfg = dict(plugins or {})
    plug_cfg['us_exit_mode'] = {'mode': eff_exit_mode}
    bullet_cfg = plug_cfg.get('panic_bullet') or {}
    bullet_enabled = bool(bullet_cfg.get('enabled', False))

    bundle = build_engine_bundle(
        'us',
        eff_strategy_id,
        universe=universe,
        params=params,
        plugins=plug_cfg,
    )
    state = PortfolioState(
        cash=INITIAL_CASH,
        bullet=BulletState(
            enabled=bullet_enabled,
            reserve_pct=float(bullet_cfg.get('reserve_pct', 0.10)),
        ),
    )

    run_dates = list(all_dates[bt_start_idx:])
    day_results, _ = DailyPortfolioEngine().run_range(
        run_dates,
        state,
        ctx,
        bundle,
        record_holdings=daily,
        initial_rebalance=bullet_enabled,
    )

    # 仅保留实际回测区间净值，避免预热期平线扭曲净值曲线与 Sharpe 计算
    equity_history: list[dict] = []

    spy_start_price = float(ctx.bench_close.iloc[bt_start_idx])
    spy_brake_days = 0
    vix_brake_days = 0
    breadth_cap_days = 0
    max_sector_hold = 0
    top_sector_pct_sum = 0.0
    conc_days = 0
    total_commission = 0.0
    trades: list[dict] = []
    daily_holdings: list[dict] = []

    for r in day_results:
        snap = r.snapshot
        d_ts = pd.Timestamp(snap.snapshot_date)
        spy_p = float(ctx.bench_close.get(d_ts, spy_start_price))
        spy_eq = INITIAL_CASH * spy_p / spy_start_price
        equity_history.append({
            'date': snap.snapshot_date,
            'equity': round(float(snap.net_liquidation), 2),
            'spy_equity': round(float(spy_eq), 2),
            'bullet_total': round(float(snap.bullet_cash + snap.bullet_market_value), 2),
        })
        if r.spy_brake:
            spy_brake_days += 1
        if r.vix_brake:
            vix_brake_days += 1
        if r.breadth_weak:
            breadth_cap_days += 1
        for f in r.fills:
            total_commission += float(f.commission)
            if f.action == 'SELL':
                trades.append({
                    'symbol': f.symbol,
                    'sleeve': f.sleeve,
                    'entry_date': f.entry_date or snap.snapshot_date,
                    'exit_date': f.trade_date,
                    'entry_price': round(float(f.entry_price or 0.0), 4),
                    'exit_price': round(float(f.price), 4),
                    'qty': int(f.shares),
                    'pnl': round(float(f.pnl or 0.0), 2),
                    'return': round(float(f.ret or 0.0), 6),
                    'days_held': int(f.days_held or 0),
                    'exit_reason': f.reason,
                    'commission': round(float(f.commission), 4),
                })
        if daily:
            daily_holdings.append({
                'date': snap.snapshot_date,
                'equity': round(float(snap.net_liquidation), 2),
                'cash': round(float(snap.cash + snap.bullet_cash), 2),
                'holdings': snap.holdings,
            })
            if snap.holdings:
                sec_cnt: dict[str, int] = {}
                for h in snap.holdings:
                    sec = ctx.sector_map.get(h['symbol'], 'Unknown')
                    sec_cnt[sec] = sec_cnt.get(sec, 0) + 1
                peak_s = max(sec_cnt.values())
                max_sector_hold = max(max_sector_hold, peak_s)
                top_sector_pct_sum += peak_s / len(snap.holdings)
                conc_days += 1

    last_date = all_dates[-1]
    open_positions = []
    for (_, _), pos in state.positions.items():
        df = ctx.stock_data.get(pos.symbol)
        cur_p = float(df.loc[last_date, 'close']) if (df is not None and last_date in df.index) else pos.last_close
        pnl = (cur_p - pos.avg_cost) * pos.shares
        ret = (cur_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
        open_positions.append({
            'symbol': pos.symbol,
            'sleeve': pos.sleeve,
            'entry_date': pos.entry_date,
            'entry_price': round(float(pos.avg_cost), 4),
            'cur_price': round(float(cur_p), 4),
            'qty': int(pos.shares),
            'pnl': round(float(pnl), 2),
            'return': round(float(ret), 6),
            'days_held': (last_date - pd.Timestamp(pos.entry_date)).days,
        })

    equity_df = pd.DataFrame(equity_history).set_index('date')
    final = float(equity_df['equity'].iloc[-1])
    total_ret = (final - INITIAL_CASH) / INITIAL_CASH
    days = (last_date - all_dates[bt_start_idx]).days
    ann_ret = (1 + total_ret) ** (365 / max(days, 1)) - 1
    spy_ret = (float(ctx.bench_close.iloc[-1]) / spy_start_price) - 1

    eq_returns = equity_df['equity'].pct_change().dropna()
    sharpe = (float(eq_returns.mean() / eq_returns.std() * np.sqrt(252)) if eq_returns.std() > 0 else 0.0)
    roll_max = equity_df['equity'].cummax()
    max_dd = float(((equity_df['equity'] - roll_max) / roll_max).min())

    wins = [t for t in trades if t['pnl'] > 0]
    win_rate = len(wins) / len(trades) if trades else 0.0
    hold_days_list = [t['days_held'] for t in trades if isinstance(t.get('days_held'), (int, float))]
    avg_hold_days = round(float(np.mean(hold_days_list)), 1) if hold_days_list else 0.0
    bullet_buys_n = sum(r.bullet_buy_count for r in day_results)
    period_breakdown = compute_period_breakdown(
        equity_history,
        trades,
        initial_cash=INITIAL_CASH,
    )

    summary = {
        'initial_cash': INITIAL_CASH,
        'final_equity': round(final, 2),
        'total_return': round(total_ret, 6),
        'annual_return': round(ann_ret, 6),
        'spy_return': round(spy_ret, 6),
        'excess_return': round(total_ret - spy_ret, 6),
        'max_drawdown': round(max_dd, 6),
        'sharpe': round(sharpe, 4),
        'total_trades': len(trades),
        'win_rate': round(win_rate, 4),
        'avg_hold_days': avg_hold_days,
        'total_commission': round(total_commission, 2),
        'spy_brake_days': spy_brake_days,
        'vix_brake_days': vix_brake_days,
        'breadth_cap_days': breadth_cap_days,
        'universe': universe,
        'universe_count': len(ctx.tradable_pool),
        'pool_mode': 'strict',
        'strategy_id': eff_strategy_id,
        'exit_mode': eff_exit_mode,
        'position_pct': round(float(params.get('position_pct', config.POSITION_PCT)), 4),
        'max_sector_hold': max_sector_hold,
        'avg_top_sector_pct': round(top_sector_pct_sum / conc_days, 4) if conc_days else 0.0,
        'bt_start': str(all_dates[bt_start_idx].date()),
        'bt_end': str(last_date.date()),
        'days': days,
        'bullet_enabled': bullet_enabled,
        'bullet_trades': bullet_buys_n,
        'bullet_realized_pnl': round(float(state.bullet.realized_pnl), 2),
    }

    return {
        'params': {
            'period': period, 'start': start, 'end': end,
            'universe': universe, 'top': top, 'pool_mode': 'strict',
            'initial_cash': INITIAL_CASH,
            'position_pct': params.get('position_pct'),
            'exit_mode': eff_exit_mode,
            'strategy_id': eff_strategy_id, 'plugins': plug_cfg,
            'min_cap_b': overrides['min_cap_b'], 'max_cap_b': overrides['max_cap_b'],
            'deny_industries': overrides['deny_industries'],
        },
        'summary': summary,
        'equity_curve': equity_history,
        'period_breakdown': period_breakdown,
        'trades': trades,
        'open_positions': open_positions,
        'daily_holdings': daily_holdings if daily else [],
    }


def print_report(result: dict, daily: bool = False):
    """将 run_backtest() 的返回值打印为 CLI 格式报告"""
    s  = result['summary']
    p  = result['params']
    trades        = result['trades']
    open_positions = result['open_positions']

    wins         = [t for t in trades if t['pnl'] > 0]
    stop_losses  = [t for t in trades if t.get('exit_reason') == '止损']
    trail_stops  = [t for t in trades if t.get('exit_reason') == '移动止损']
    vol_div_exits = [t for t in trades if t.get('exit_reason') == '量价背离']
    hard_stops   = [t for t in trades if t.get('exit_reason') == '硬止损']            # simple 模式 -15%
    ema_breaks   = [t for t in trades if t.get('exit_reason') == '跌破EMA21两日']      # simple 模式 EMA21

    print(f"\n{'='*60}")
    print(f"  RS 动量策略回测报告  [{s['universe'].upper()}]  客观严格单路")
    print(f"  {s['bt_start']} → {s['bt_end']}（{s['days']} 天）")
    print(f"  执行方式：T 日信号 → T+1 开盘价成交（OPG 模式）")
    print(f"{'='*60}")
    print(f"  初始资金        ${s['initial_cash']:>14,}")
    print(f"  最终净值        ${s['final_equity']:>14,.0f}")
    print(f"  总收益率        {s['total_return']:>14.1%}")
    print(f"  手续费合计      ${s['total_commission']:>14,.2f}")
    print(f"  年化收益        {s['annual_return']:>14.1%}")
    print(f"  SPY 同期收益    {s['spy_return']:>14.1%}  ← 基准")
    print(f"  超额收益        {s['excess_return']:>14.1%}  ← {'跑赢' if s['excess_return'] > 0 else '跑输'}大盘")
    print(f"  最大回撤        {s['max_drawdown']:>14.1%}")
    print(f"  Sharpe          {s['sharpe']:>14.2f}")
    if 'max_sector_hold' in s:
        print(f"  峰值同行业并持  {s['max_sector_hold']:>11} 只  (日均最大行业占比 {s.get('avg_top_sector_pct',0):.0%})")
    brake_pct = s['spy_brake_days'] / max(s['days'], 1) * 100
    print(f"  SPY熔断天数     {s['spy_brake_days']:>11} 天  ({brake_pct:.0f}% 回测期)")
    if s.get('vix_brake_days', 0) > 0:
        vix_pct = s['vix_brake_days'] / max(s['days'], 1) * 100
        print(f"  VIX熔断天数     {s['vix_brake_days']:>11} 天  ({vix_pct:.0f}% 回测期)")
    if s.get('breadth_cap_days', 0) > 0:
        br_pct = s['breadth_cap_days'] / max(s['days'], 1) * 100
        print(f"  宽度限仓天数    {s['breadth_cap_days']:>11} 天  ({br_pct:.0f}% 回测期)")
    print(f"  已平仓交易      {s['total_trades']:>14} 笔")
    print(f"  胜率            {s['win_rate']:>14.1%}")
    if trades:
        avg_win  = np.mean([t['pnl'] for t in wins]) if wins else 0
        avg_loss = np.mean([t['pnl'] for t in trades if t['pnl'] <= 0]) or 0
        print(f"  平均盈利        ${avg_win:>14,.0f}")
        print(f"  平均亏损        ${avg_loss:>14,.0f}")
        # 出场原因统计（按实际出现的原因显示，兼容 legacy 多层止损 / simple 两条规则）
        if hard_stops:
            print(f"  -15%硬止损触发  {len(hard_stops):>14} 笔  (总亏损 ${sum(t['pnl'] for t in hard_stops):,.0f})")
        if ema_breaks:
            print(f"  EMA21两日破位   {len(ema_breaks):>14} 笔  (平均 {np.mean([t['return'] for t in ema_breaks]):+.1%} 退出)")
        if stop_losses:
            print(f"  ATR/固定止损    {len(stop_losses):>14} 笔  (总亏损 ${sum(t['pnl'] for t in stop_losses):,.0f})")
        if trail_stops:
            ts_total = sum(t['pnl'] for t in trail_stops)
            ts_avg   = np.mean([t['return'] for t in trail_stops])
            print(f"  移动止损触发    {len(trail_stops):>14} 笔  (总盈亏 ${ts_total:,.0f}，平均 {ts_avg:+.1%} 退出)")
        if vol_div_exits:
            print(f"  量价背离触发    {len(vol_div_exits):>14} 笔")

    if trades:
        print(f"\n{'='*60}")
        print(f"  已平仓交易明细（共 {len(trades)} 笔）")
        print(f"{'='*60}")
        print(f"  {lj('股票',7)}{rj('买入日',12)}{rj('卖出日',12)}{rj('买入价',9)}{rj('卖出价',9)}{rj('收益率',8)}  {rj('盈亏',10)}  原因")
        print(f"  {'-'*80}")
        for t in sorted(trades, key=lambda x: x['exit_date']):
            print(f"  {t['symbol']:<7}"
                  f"{t['entry_date']:>12}"
                  f"{t['exit_date']:>12}"
                  f"{t['entry_price']:>9.2f}"
                  f"{t['exit_price']:>9.2f}"
                  f"{t['return']:>+8.1%}"
                  f"  ${t['pnl']:>+9,.0f}"
                  f"  {t.get('exit_reason', '')}")

    if open_positions:
        print(f"\n{'='*60}")
        print(f"  当前未平仓持仓（{len(open_positions)} 只）")
        print(f"{'='*60}")
        print(f"  {lj('股票',7)}{rj('买入日',12)}{rj('买入价',9)}{rj('现价',9)}{rj('收益率',8)}  {rj('浮盈',10)}{rj('持仓天数',10)}")
        print(f"  {'-'*67}")
        total_open_pnl = 0
        for p in sorted(open_positions, key=lambda x: x['return'], reverse=True):
            total_open_pnl += p['pnl']
            print(f"  {p['symbol']:<7}"
                  f"{p['entry_date']:>12}"
                  f"{p['entry_price']:>9.2f}"
                  f"{p['cur_price']:>9.2f}"
                  f"{p['return']:>+8.1%}"
                  f"  ${p['pnl']:>+9,.0f}"
                  f"{p['days_held']:>8}天")
        print(f"  {'-'*67}")
        print(f"  {'持仓浮盈合计':<20}{'':>18}  ${total_open_pnl:>+9,.0f}")

    if daily and result.get('daily_holdings'):
        _print_daily_holdings(result['daily_holdings'], last_n=50)


def _print_daily_holdings(daily_holdings, last_n=50):
    """打印最近 N 个交易日的每日持仓明细"""
    recent = daily_holdings[-last_n:]
    if not recent:
        return

    print(f"\n{'='*90}")
    print(f"  每日持仓明细（最近 {len(recent)} 个交易日）")
    print(f"{'='*90}")

    for day in recent:
        date_str = day['date']
        n_hold = len(day['holdings'])
        invested = sum(h['market_value'] for h in day['holdings'])
        cash_pct = day['cash'] / day['equity'] * 100 if day['equity'] > 0 else 0

        print(f"\n  {date_str}  净值 ${day['equity']:>12,.0f}  "
              f"现金 ${day['cash']:>10,.0f}({cash_pct:.0f}%)  "
              f"持仓 {n_hold} 只  投资 ${invested:>10,.0f}")

        if day['holdings']:
            print(f"    {lj('股票',7)}{rj('数量',6)}{rj('买入价',9)}{rj('现价',9)}{rj('收益率',8)}  {rj('市值',10)}")
            print(f"    {'-'*51}")
            for h in day['holdings']:
                print(f"    {h['symbol']:<7}{h['qty']:>6}"
                      f"{h['entry_price']:>9.2f}{h['cur_price']:>9.2f}"
                      f"{h['return']:>+8.1%}  ${h['market_value']:>9,.0f}")
        else:
            print(f"    （空仓）")


def run():
    """CLI 入口：解析参数 → run_backtest() → 打印报告"""
    args = _parse_args()
    print(f"获取股票池（sp500+ndx）...")
    result = run_backtest(
        period=args.period,
        top=args.top,
        start=args.start,
        end=args.end,
        universe='sp500+ndx',
        daily=args.daily,
        pool_mode=args.pool_mode,
        exit_mode=args.exit_mode,
        min_cap_b=args.min_cap_b,
        max_cap_b=args.max_cap_b,
        deny_industries=args.deny_industries,
    )
    print_report(result, daily=args.daily)


if __name__ == '__main__':
    run()
