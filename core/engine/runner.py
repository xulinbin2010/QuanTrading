"""统一日线组合推进引擎（DailyPortfolioEngine）与上下文构建器。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd

import config
from core.cn_data_store import AStockDataStore, standardize_ohlcv_df
from core.cn_market import classify_cn_board, get_board_config, is_cn_tradable_code
from core.cn_regime import compute_cn_regime_series
from core.cn_universe import get_cn_names, get_cn_tickers
from core.data_store import DataStore
from core.market_regime import compute_mss_series
from core.universe import US_CORE_UNIVERSE, get_stock_info, get_tickers, is_non_tradable_symbol, normalize_us_universe
from strategies.factors.atr import compute_atr
from .plugins import EngineBundle
from .types import (
    DailySnapshot,
    DayResult,
    MarketContext,
    OrderIntent,
    PortfolioState,
    PositionState,
    RegimeDecision,
    TradeFill,
)


def _last_known_close(df: pd.DataFrame | None, as_of: pd.Timestamp, fallback: float) -> float:
    if df is None or df.empty:
        return fallback
    if as_of in df.index:
        return float(df.loc[as_of, 'close'])
    sub = df.loc[:as_of]
    if sub.empty:
        return fallback
    return float(sub['close'].loc[sub.index[-1]])


def build_us_context(
    universe: str = US_CORE_UNIVERSE,
    start_date: str = '',
    end_date: str | None = None,
    *,
    held_symbols: list[str] | None = None,
    tickers_override: list[str] | None = None,
    auto_update: bool = False,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_info: dict[str, dict] | None = None,
    spy_brake_period: int | None = None,
    compute_ema21: bool = False,
    lookback_days: int = 400,
    local_only_info: bool | None = None,
) -> MarketContext:
    """预加载美股行情与技术指标上下文（同市场多组合可共享复用）。"""
    universe = normalize_us_universe(universe)
    local_only = not auto_update
    tickers = list(tickers_override) if tickers_override is not None else get_tickers(universe, local_only=local_only)
    all_syms = list(dict.fromkeys(tickers + list(held_symbols or []) + ['SPY', '^VIX']))

    dl_start = (pd.Timestamp(start_date) - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
    dl_end = end_date or date.today().strftime('%Y-%m-%d')

    if preloaded_data is not None:
        all_data = {s: preloaded_data[s] for s in all_syms if s in preloaded_data}
    else:
        store = DataStore()
        all_data = store.get(all_syms, start=dl_start, end=dl_end, min_rows=40, auto_update=auto_update)

    spy_df = all_data.get('SPY')
    if spy_df is None or len(spy_df) < 65:
        raise RuntimeError('SPY 数据不足，请先前往「任务调度」补齐美股行情')

    spy_close = spy_df['close'].astype(float)
    all_dates = spy_df.index

    stock_data = {
        s: df for s, df in all_data.items()
        if s != 'SPY' and not is_non_tradable_symbol(s)
    }
    # 恐慌子弹可能会交易 SPY，因此将 SPY 也纳入可查询标的字典，但策略层（RSMomentumPlugin）只从 stock_data 选股
    price_lookup = dict(stock_data)
    price_lookup['SPY'] = spy_df

    atr_series: dict[str, pd.Series] = {}
    for sym, df in stock_data.items():
        try:
            atr_series[sym] = compute_atr(df.copy())['atr14']
        except Exception:
            pass

    ema21_series: dict[str, pd.Series] = {}
    if compute_ema21:
        for sym, df in stock_data.items():
            try:
                ema21_series[sym] = df['close'].ewm(span=21, adjust=False).mean()
            except Exception:
                pass

    vix_df = all_data.get('^VIX')
    vix_close = vix_df['close'].astype(float) if (vix_df is not None and len(vix_df) > 0) else pd.Series(dtype=float)

    close_cols = {s: df['close'] for s, df in stock_data.items() if len(df) >= 201}
    if close_cols:
        close_mat = pd.DataFrame(close_cols)
        breadth_series = (close_mat > close_mat.rolling(200).mean()).mean(axis=1)
    else:
        breadth_series = pd.Series(dtype=float)

    mss_series = compute_mss_series(spy_close, vix_close, breadth_series)
    brake_p = int(spy_brake_period if spy_brake_period is not None else getattr(config, 'SPY_BRAKE_PERIOD', 20))
    spy_rolling_ret = spy_close.pct_change(periods=brake_p)
    spy_rolling_high = spy_close.rolling(252, min_periods=60).max()
    spy_252d_dd = (spy_close / spy_rolling_high - 1.0).fillna(0.0)

    info_syms = list(stock_data.keys())
    info_local_only = local_only if local_only_info is None else bool(local_only_info)
    if preloaded_info is not None:
        info_map = {s: preloaded_info[s] for s in info_syms if s in preloaded_info}
    else:
        info_map = get_stock_info(info_syms, local_only=info_local_only) if info_syms else {}

    sector_map = {s: (info_map.get(s, {}).get('sector') or 'Unknown') for s in stock_data}
    industry_map = {s: info_map.get(s, {}).get('industry') for s in stock_data}

    return MarketContext(
        market='us',
        universe=universe,
        bench_symbol='SPY',
        bench_name='SPY',
        bench_df=spy_df,
        bench_close=spy_close,
        all_dates=all_dates,
        stock_data=price_lookup,
        tradable_pool=stock_data,
        atr_series=atr_series,
        ema21_series=ema21_series,
        vix_close=vix_close,
        breadth_series=breadth_series,
        mss_series=mss_series,
        spy_rolling_ret=spy_rolling_ret,
        spy_252d_dd=spy_252d_dd,
        cn_regime_df=None,
        names={s: s for s in price_lookup},
        sector_map=sector_map,
        industry_map=industry_map,
        info_map=info_map,
        board_cfg=None,
    )


def build_cn_context(
    board: str,
    start_date: str,
    end_date: str | None = None,
    *,
    held_symbols: list[str] | None = None,
    filter_stale_tradable: bool = True,
    breadth_override_pct: float | None = None,
    store: AStockDataStore | None = None,
    preloaded_data: dict[str, pd.DataFrame] | None = None,
    preloaded_bench: pd.DataFrame | None = None,
    preloaded_names: dict[str, str] | None = None,
    lookback_days: int = 220,
) -> MarketContext:
    """预加载 A 股单板块行情、ATR 与板块三级大盘温度上下文。"""
    bcfg = get_board_config(board)
    dflt = bcfg['defaults']
    data_store = store or AStockDataStore()

    dl_start = (pd.Timestamp(start_date) - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
    dl_end = end_date or date.today().strftime('%Y-%m-%d')

    if preloaded_bench is not None:
        bench_df = standardize_ohlcv_df(preloaded_bench)
        mask = bench_df.index >= pd.Timestamp(dl_start)
        if end_date:
            mask = mask & (bench_df.index <= pd.Timestamp(end_date))
        bench_df = bench_df[mask]
    else:
        bench_df = data_store.get_index(bcfg['benchmark'], start=dl_start, end=dl_end, auto_update=False)

    if bench_df is None or bench_df.empty or len(bench_df) < 65:
        raise RuntimeError(f'{bcfg["benchmark_name"]} ({bcfg["benchmark"]}) 本地行情不足，请先前往「任务调度」执行 A 股行情补齐')

    names = preloaded_names if preloaded_names is not None else get_cn_names(local_only=True)
    held_set = {str(s).strip() for s in (held_symbols or []) if s}

    if preloaded_data is not None:
        raw_data = {k: standardize_ohlcv_df(v) for k, v in preloaded_data.items()}
    else:
        tickers = get_cn_tickers(board, local_only=True)
        all_codes = list(dict.fromkeys(tickers + list(held_set)))
        raw_data = data_store.get(all_codes, start=dl_start, end=dl_end, min_rows=40, auto_update=False)

    bench_close = bench_df['close'].astype(float)
    all_dates = bench_df.index
    stale_cutoff = all_dates[-1] - pd.Timedelta(days=10)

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
        if not filter_stale_tradable:
            if classify_cn_board(code) == board and is_cn_tradable_code(code, names.get(code)) and len(df) >= 65:
                tradable_pool[code] = df
        else:
            if (
                classify_cn_board(code) == board
                and is_cn_tradable_code(code, names.get(code))
                and len(df) >= 65
                and df.index[-1] >= stale_cutoff
            ):
                tradable_pool[code] = df

    if not stock_data:
        raise RuntimeError(f'{bcfg["name"]} 本地可用行情为空，请先同步数据')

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

    cn_regime_df = compute_cn_regime_series(
        bench_close,
        breadth_series=breadth_series,
        bear_brake_pct=float(dflt['bear_brake_pct']),
        breadth_override_pct=breadth_override_pct,
    )

    return MarketContext(
        market='cn',
        universe=board,
        bench_symbol=bcfg['benchmark'],
        bench_name=bcfg['benchmark_name'],
        bench_df=bench_df,
        bench_close=bench_close,
        all_dates=all_dates,
        stock_data=stock_data,
        tradable_pool=tradable_pool,
        atr_series=atr_series,
        ema21_series={},
        vix_close=pd.Series(dtype=float),
        breadth_series=breadth_series,
        mss_series=pd.Series(dtype=float),
        spy_rolling_ret=pd.Series(dtype=float),
        spy_252d_dd=pd.Series(dtype=float),
        cn_regime_df=cn_regime_df,
        names=names,
        sector_map={},
        industry_map={},
        info_map={},
        board_cfg=bcfg,
    )


class DailyPortfolioEngine:
    """统一日线组合推进引擎（回测、Walk-Forward 与策略实验室共用）。"""

    def evaluate_close(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        ctx: MarketContext,
        bundle: EngineBundle,
        prepared: dict[str, Any],
    ) -> dict[str, Any]:
        """在 eval_date 收盘时点（严格 <= eval_date）生成次日待执行卖/买与子弹信号。"""
        regime: RegimeDecision = bundle.regime.evaluate(eval_date, ctx, bundle.params)
        regime = bundle.strategy.adjust_regime(regime, bundle.params, state=state)

        extra_sells = bundle.strategy.extra_sells(eval_date, state, regime, ctx, prepared, bundle.params)
        sells_main = bundle.exit_plugin.check_exits(
            eval_date, state, regime, ctx, prepared, bundle.params, extra_sells
        )
        buys_main = bundle.strategy.select_buys(
            eval_date, state, regime, ctx, prepared, bundle.params, selling_syms=set(sells_main.keys())
        )

        bullet_intents: list[OrderIntent] = []
        if bundle.reserve is not None and state.bullet.enabled:
            bullet_intents = bundle.reserve.evaluate(eval_date, state, ctx, bundle.params.get('bullet_params') or bundle.params)

        bullet_sells = {i.symbol: i.reason for i in bullet_intents if i.side == 'SELL'}
        bullet_buys = [i for i in bullet_intents if i.side == 'BUY']

        return {
            'regime': regime,
            'sells_main': sells_main,
            'buys_main': buys_main,
            'bullet_sells': bullet_sells,
            'bullet_buys': bullet_buys,
        }

    def step_one_day(
        self,
        cur_date: pd.Timestamp,
        prev_date: pd.Timestamp | None,
        state: PortfolioState,
        ctx: MarketContext,
        bundle: EngineBundle,
        prepared: dict[str, Any],
        *,
        record_holdings: bool = False,
    ) -> DayResult:
        """原子推进单个交易日（T-1 收盘信号 → T 日开盘撮合 → T 日收盘估值）。"""
        cur_str = str(cur_date.date())
        fills: list[TradeFill] = []
        limit_up_skipped = 0
        limit_down_deferred = 0
        suspended_deferred = 0
        bullet_buy_count = 0
        bullet_sell_count = 0
        spy_brake = False
        vix_brake = False
        breadth_weak = False

        if prev_date is not None:
            plan = self.evaluate_close(prev_date, state, ctx, bundle, prepared)
            prev_regime: RegimeDecision = plan['regime']
            spy_brake = bool(prev_regime.brake_flags.get('spy_brake', False))
            vix_brake = bool(prev_regime.brake_flags.get('vix_brake', False))
            breadth_weak = bool(prev_regime.brake_flags.get('breadth_weak', False))

            # ── 1a) 执行主策略开盘卖出（含停牌/T+1/一字跌停顺延持久化）──
            sells_main: dict[str, str] = plan['sells_main']
            for sym, reason in list(sells_main.items()):
                key = (sym, 'main')
                pos = state.positions.get(key)
                if pos is None:
                    continue
                df = ctx.stock_data.get(sym)
                ok, defer_tag = bundle.rules.can_sell(pos, cur_date, df)
                if not ok:
                    pos.pending_exit_reason = reason
                    if defer_tag == 'limit_down':
                        limit_down_deferred += 1
                    elif defer_tag == 'suspended':
                        suspended_deferred += 1
                    continue

                assert df is not None
                open_p = float(df.loc[cur_date, 'open'])
                shares = int(pos.shares)
                sell_comm = bundle.rules.calc_commission(shares, open_p, is_sell=True)
                buy_comm = float(pos.buy_commission)
                proceeds = shares * open_p - sell_comm
                pnl = proceeds - shares * pos.avg_cost - buy_comm
                ret = (open_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
                state.cash += proceeds
                state.realized_pnl += pnl
                state.positions.pop(key, None)

                fills.append(TradeFill(
                    trade_date=cur_str,
                    symbol=sym,
                    name=pos.name or ctx.names.get(sym, sym),
                    sleeve='main',
                    action='SELL',
                    shares=shares,
                    price=round(open_p, 4),
                    commission=round(sell_comm, 4),
                    pnl=round(pnl, 2),
                    ret=round(ret, 6),
                    reason=reason,
                    entry_date=pos.entry_date,
                    entry_price=round(pos.avg_cost, 4),
                    days_held=int((cur_date - pd.Timestamp(pos.entry_date)).days),
                    pool_name=pos.pool_name,
                ))

            # ── 1b) 执行恐慌子弹开盘卖出 ──
            bullet_sells: dict[str, str] = plan['bullet_sells']
            for sym, reason in list(bullet_sells.items()):
                key = (sym, 'bullet')
                pos = state.positions.get(key)
                if pos is None:
                    continue
                df = ctx.stock_data.get(sym)
                ok, _ = bundle.rules.can_sell(pos, cur_date, df)
                if not ok:
                    pos.pending_exit_reason = reason
                    continue
                assert df is not None
                open_p = float(df.loc[cur_date, 'open'])
                shares = int(pos.shares)
                sell_comm = bundle.rules.calc_commission(shares, open_p, is_sell=True)
                buy_comm = float(pos.buy_commission)
                proceeds = shares * open_p - sell_comm
                pnl = proceeds - shares * pos.avg_cost - buy_comm
                ret = (open_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
                state.bullet.cash += proceeds
                state.bullet.realized_pnl += pnl
                state.positions.pop(key, None)
                state.bullet.frozen_budget = 0.0
                state.bullet.tranches_used = 0
                state.bullet.last_buy_date = None
                state.bullet.entry_date = None
                bullet_sell_count += 1

                fills.append(TradeFill(
                    trade_date=cur_str,
                    symbol=sym,
                    name=pos.name or ctx.names.get(sym, sym),
                    sleeve='bullet',
                    action='SELL',
                    shares=shares,
                    price=round(open_p, 4),
                    commission=round(sell_comm, 4),
                    pnl=round(pnl, 2),
                    ret=round(ret, 6),
                    reason=reason,
                    entry_date=pos.entry_date,
                    entry_price=round(pos.avg_cost, 4),
                    days_held=int((cur_date - pd.Timestamp(pos.entry_date)).days),
                ))

            # ── 2a) 执行主策略开盘买入 ──
            buys_main: list[OrderIntent] = plan['buys_main']
            main_pos = state.main_positions()
            slots = prev_regime.eff_max_pos - len(main_pos)
            if prev_regime.allow_new and buys_main and slots > 0:
                main_open_nav = state.cash
                for s, p in main_pos.items():
                    sdf = ctx.stock_data.get(s)
                    if sdf is not None and cur_date in sdf.index:
                        px = float(sdf.loc[cur_date, 'open'])
                    else:
                        px = _last_known_close(sdf, cur_date, p.avg_cost)
                    main_open_nav += p.shares * px

                cash_reserve_pct = float(bundle.params.get('cash_reserve_pct', 0.0))
                min_cash = main_open_nav * cash_reserve_pct
                max_entry_slippage = float(bundle.params.get('max_entry_slippage', 0.02))
                bought = 0

                for intent in buys_main:
                    if bought >= slots:
                        break
                    sym = intent.symbol
                    if (sym, 'main') in state.positions:
                        continue
                    df = ctx.stock_data.get(sym)
                    ok, skip_tag = bundle.rules.can_buy(
                        sym, cur_date, prev_date, df, max_entry_slippage, sleeve='main',
                    )
                    if not ok:
                        if skip_tag == 'limit_up':
                            limit_up_skipped += 1
                        continue

                    assert df is not None
                    open_p = float(df.loc[cur_date, 'open'])
                    close_p = float(df.loc[cur_date, 'close'])
                    atr_val = None
                    if sym in ctx.atr_series and prev_date in ctx.atr_series[sym].index:
                        av = ctx.atr_series[sym].get(prev_date)
                        if av is not None and pd.notna(av) and float(av) > 0:
                            atr_val = float(av)

                    qty, comm, cost = bundle.rules.calc_buy_order(
                        open_p=open_p,
                        main_open_nav=main_open_nav,
                        available_cash=state.cash,
                        min_cash_reserve=min_cash,
                        atr_val=atr_val,
                        params=bundle.params,
                        sleeve='main',
                    )
                    if qty <= 0 or cost <= 0:
                        continue

                    state.cash -= cost
                    avg_cost, peak_p, stored_buy_comm = bundle.rules.format_entry_fill(
                        open_p=open_p,
                        close_p=close_p,
                        shares=int(qty),
                        commission=comm,
                    )
                    new_pos = PositionState(
                        symbol=sym,
                        sleeve='main',
                        name=ctx.names.get(sym, sym),
                        shares=int(qty),
                        avg_cost=avg_cost,
                        buy_commission=round(float(stored_buy_comm), 4),
                        entry_date=cur_str,
                        peak_price=peak_p,
                        last_close=close_p,
                        atr_at_entry=round(atr_val, 4) if atr_val is not None else None,
                        pool_name=intent.meta.get('pool'),
                        sector=ctx.sector_map.get(sym, 'Unknown'),
                        industry=ctx.industry_map.get(sym),
                        pending_exit_reason=None,
                    )
                    state.positions[(sym, 'main')] = new_pos
                    fills.append(TradeFill(
                        trade_date=cur_str,
                        symbol=sym,
                        name=new_pos.name,
                        sleeve='main',
                        action='BUY',
                        shares=int(qty),
                        price=round(open_p, 4),
                        commission=round(comm, 4),
                        reason=intent.reason,
                        pool_name=new_pos.pool_name,
                    ))
                    bought += 1

            # ── 2b) 执行恐慌子弹开盘买入 ──
            bullet_buys: list[OrderIntent] = plan['bullet_buys']
            for intent in bullet_buys:
                sym = intent.symbol
                df = ctx.stock_data.get(sym)
                ok, _ = bundle.rules.can_buy(sym, cur_date, prev_date, df, 1.0, sleeve='bullet')
                if not ok:
                    continue
                assert df is not None
                open_p = float(df.loc[cur_date, 'open'])
                close_p = float(df.loc[cur_date, 'close'])
                if state.bullet.tranches_used == 0 and state.bullet.frozen_budget <= 0:
                    state.bullet.frozen_budget = float(state.bullet.cash)
                qty, comm, cost = bundle.rules.calc_buy_order(
                    open_p=open_p,
                    main_open_nav=0.0,
                    available_cash=state.bullet.cash,
                    min_cash_reserve=0.0,
                    atr_val=None,
                    params=bundle.params,
                    sleeve='bullet',
                    target_budget=intent.target_budget,
                )
                if qty <= 0 or cost <= 0:
                    continue
                state.bullet.cash -= cost
                state.bullet.tranches_used += 1
                state.bullet.last_buy_date = cur_str
                if state.bullet.entry_date is None:
                    state.bullet.entry_date = cur_str
                bullet_buy_count += 1

                key = (sym, 'bullet')
                existing = state.positions.get(key)
                if existing is None:
                    state.positions[key] = PositionState(
                        symbol=sym,
                        sleeve='bullet',
                        name=ctx.names.get(sym, sym),
                        shares=int(qty),
                        avg_cost=round(open_p, 4),
                        buy_commission=round(comm, 4),
                        entry_date=cur_str,
                        peak_price=max(open_p, close_p),
                        last_close=close_p,
                    )
                else:
                    total_shares = existing.shares + int(qty)
                    total_val = existing.shares * existing.avg_cost + int(qty) * open_p
                    existing.shares = total_shares
                    existing.avg_cost = round(total_val / total_shares, 4)
                    existing.buy_commission = round(existing.buy_commission + comm, 4)
                    existing.peak_price = max(existing.peak_price, open_p, close_p)
                    existing.last_close = close_p

                fills.append(TradeFill(
                    trade_date=cur_str,
                    symbol=sym,
                    name=ctx.names.get(sym, sym),
                    sleeve='bullet',
                    action='BUY',
                    shares=int(qty),
                    price=round(open_p, 4),
                    commission=round(comm, 4),
                    reason=intent.reason,
                ))

            state.eval_day_counter += 1

        # ── 3) 收盘估值与峰值刷新 ──
        main_mv = 0.0
        bullet_mv = 0.0
        unrealized = 0.0
        snap_holdings: list[dict[str, Any]] = []

        for (sym, sleeve), pos in state.positions.items():
            df = ctx.stock_data.get(sym)
            close_p = _last_known_close(df, cur_date, pos.avg_cost)
            pos.last_close = close_p
            pos.peak_price = max(float(pos.peak_price), close_p)
            mv = pos.shares * close_p
            if sleeve == 'bullet':
                bullet_mv += mv
            else:
                main_mv += mv
            unrealized += pos.shares * (close_p - pos.avg_cost)
            if record_holdings:
                ret_p = (close_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
                snap_holdings.append({
                    'symbol': sym,
                    'name': pos.name or ctx.names.get(sym, sym),
                    'sleeve': sleeve,
                    'qty': int(pos.shares),
                    'entry_price': round(float(pos.avg_cost), 4),
                    'cur_price': round(float(close_p), 4),
                    'return': round(float(ret_p), 6),
                    'market_value': round(float(mv), 2),
                })

        total_nav = state.cash + main_mv + state.bullet.cash + bullet_mv
        if bundle.reserve is not None and state.bullet.enabled:
            bundle.reserve.rebalance_idle(state, total_nav, bundle.params.get('bullet_params') or bundle.params)
            total_nav = state.cash + main_mv + state.bullet.cash + bullet_mv

        bench_val = float(ctx.bench_close.loc[cur_date]) if cur_date in ctx.bench_close.index else None
        cur_reg_state = bundle.regime.evaluate(cur_date, ctx, bundle.params).state

        if record_holdings:
            snap_holdings.sort(key=lambda x: x['return'], reverse=True)

        snapshot = DailySnapshot(
            snapshot_date=cur_str,
            net_liquidation=round(total_nav, 2),
            cash=round(state.cash, 2),
            market_value=round(main_mv, 2),
            bullet_cash=round(state.bullet.cash, 2),
            bullet_market_value=round(bullet_mv, 2),
            unrealized_pnl=round(unrealized, 2),
            realized_pnl=round(state.realized_pnl, 2),
            bullet_realized_pnl=round(state.bullet.realized_pnl, 2),
            bench_close=round(bench_val, 4) if bench_val is not None else None,
            regime_state=cur_reg_state,
            positions_count=len(state.positions),
            holdings=snap_holdings,
        )
        return DayResult(
            trade_date=cur_str,
            fills=fills,
            snapshot=snapshot,
            limit_up_skipped=limit_up_skipped,
            limit_down_deferred=limit_down_deferred,
            suspended_deferred=suspended_deferred,
            spy_brake=spy_brake,
            vix_brake=vix_brake,
            breadth_weak=breadth_weak,
            regime_state=cur_reg_state,
            bullet_buy_count=bullet_buy_count,
            bullet_sell_count=bullet_sell_count,
        )

    def run_range(
        self,
        target_dates: list[pd.Timestamp],
        state: PortfolioState,
        ctx: MarketContext,
        bundle: EngineBundle,
        *,
        prepared: dict[str, Any] | None = None,
        record_holdings: bool = False,
        initial_rebalance: bool = True,
    ) -> tuple[list[DayResult], dict[str, Any]]:
        """在指定交易日序列上连续推进引擎（回测与热启动共用）。"""
        prep = prepared if prepared is not None else bundle.strategy.prepare(ctx, bundle.params)

        if (
            initial_rebalance
            and bundle.reserve is not None
            and state.bullet.enabled
            and state.bullet.cash <= 0
            and not state.bullet_positions()
            and state.bullet.tranches_used == 0
        ):
            bundle.reserve.rebalance_idle(state, state.cash, bundle.params.get('bullet_params') or bundle.params)

        results: list[DayResult] = []
        for cur_date in target_dates:
            idx = int(ctx.all_dates.get_loc(cur_date))
            prev_date = ctx.all_dates[idx - 1] if idx > 0 else None
            day_res = self.step_one_day(
                cur_date=cur_date,
                prev_date=prev_date,
                state=state,
                ctx=ctx,
                bundle=bundle,
                prepared=prep,
                record_holdings=record_holdings,
            )
            results.append(day_res)
        return results, prep

    def preview_next_day(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        ctx: MarketContext,
        bundle: EngineBundle,
        *,
        prepared: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """复用收盘信号评估生成下一交易日候选预览。"""
        prep = prepared if prepared is not None else bundle.strategy.prepare(ctx, bundle.params)
        plan = self.evaluate_close(eval_date, state, ctx, bundle, prep)
        regime: RegimeDecision = plan['regime']
        main_pos = state.main_positions()
        sells_main: dict[str, str] = plan['sells_main']
        buys_main: list[OrderIntent] = plan['buys_main']
        active_after_sell = len(main_pos) - len(sells_main)
        slots_avail = max(0, regime.eff_max_pos - active_after_sell) if regime.allow_new else 0

        sell_list = [
            {
                'symbol': sym,
                'name': main_pos[sym].name if sym in main_pos else ctx.names.get(sym, sym),
                'sleeve': 'main',
                'reason': reason,
            }
            for sym, reason in sells_main.items()
        ]
        for sym, reason in plan['bullet_sells'].items():
            sell_list.append({
                'symbol': sym,
                'name': ctx.names.get(sym, sym),
                'sleeve': 'bullet',
                'reason': reason,
            })

        buy_list = [
            {
                'symbol': b.symbol,
                'name': b.meta.get('name') or ctx.names.get(b.symbol, b.symbol),
                'sleeve': 'main',
                'close': b.meta.get('close'),
                'score': b.score,
                'rs_score': b.meta.get('rs_score', b.score),
                'score_label': b.meta.get('score_label', 'RS评分'),
                'vol_ratio': b.meta.get('vol_ratio'),
                'sector': b.meta.get('sector'),
                'reason': b.reason,
            }
            for b in buys_main[: max(10, slots_avail * 2)]
        ]
        for b in plan['bullet_buys']:
            buy_list.append({
                'symbol': b.symbol,
                'name': ctx.names.get(b.symbol, b.symbol),
                'sleeve': 'bullet',
                'close': float(ctx.bench_close.loc[eval_date]) if eval_date in ctx.bench_close.index else None,
                'score': b.score,
                'rs_score': None,
                'score_label': 'VIX',
                'vol_ratio': None,
                'sector': 'ETF',
                'reason': b.reason,
            })

        return {
            'signal_date': str(eval_date.date()),
            'regime_state': regime.state,
            'regime_score': regime.score,
            'allow_new': regime.allow_new,
            'eff_max_pos': regime.eff_max_pos,
            'slots_available': slots_avail,
            'block_reason': regime.block_reason,
            'sells': sell_list,
            'buys': buy_list,
        }
