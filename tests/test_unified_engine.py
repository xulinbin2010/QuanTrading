"""统一日线引擎与可插拔插件单元测试（纯离线合成行情）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.engine import (
    BulletState,
    DailyPortfolioEngine,
    PortfolioState,
    build_cn_context,
    build_us_context,
)
from core.engine.plugins import PanicBulletPlugin
from strategies.registry import (
    build_engine_bundle,
    list_plugins,
    list_strategies,
    snapshot_cn_default_params,
    snapshot_us_default_params,
)


def _make_ohlcv(dates: pd.DatetimeIndex, closes: np.ndarray, volume: float = 1_000_000.0) -> pd.DataFrame:
    return pd.DataFrame({
        'open': closes,
        'high': closes * 1.01,
        'low': closes * 0.99,
        'close': closes,
        'volume': np.full(len(dates), volume, dtype=float),
    }, index=dates)


def test_registry_lists_strategies_and_plugins():
    us_strats = list_strategies('us')
    cn_strats = list_strategies('cn')
    assert {s['id'] for s in us_strats} == {'rs_momentum'}
    assert {s['id'] for s in cn_strats} == {'cn_rs_momentum', 'cn_rotation', 'cn_n_wave'}
    assert {s['id'] for s in list_strategies('us', include_backtest_only=True)} == {'rs_momentum', 'dynamic_factor'}
    assert any(p['id'] == 'panic_bullet' for p in list_plugins('us'))
    cn_reg_plug = next(p for p in list_plugins('cn') if p['id'] == 'cn_regime')
    assert any(opt['value'] == 'guarded_bear' for opt in cn_reg_plug['options'])


def test_panic_bullet_never_trades_vix():
    with pytest.raises(ValueError):
        PanicBulletPlugin(target_symbol='^VIX')


def test_panic_bullet_rebalance_tranches_and_vix_exit():
    dates = pd.bdate_range('2024-01-02', periods=300)
    n = len(dates)
    # 前 260 天温和上涨；260..275 暴跌触发恐慌（回撤 >= 18%，VIX=38）；285 起 VIX 回落到 18
    spy_c = np.linspace(100.0, 130.0, n)
    spy_c[260:280] = 104.0  # 相对 130 回撤 -20% <= -15%
    spy_c[280:] = 112.0

    vix_c = np.full(n, 16.0)
    vix_c[260:282] = 38.0   # >= 35
    vix_c[282:286] = 24.0   # 仍在 20~35 之间（不加仓也不退出）
    vix_c[286:] = 18.0      # < 20 触发退出

    # 一只正常动量股（用于测试主策略资金与子弹池隔离）
    aapl_c = np.linspace(50.0, 90.0, n)
    preloaded = {
        'SPY': _make_ohlcv(dates, spy_c),
        '^VIX': _make_ohlcv(dates, vix_c),
        'AAPL': _make_ohlcv(dates, aapl_c),
    }
    info = {'AAPL': {'sector': 'Technology', 'industry': 'Consumer Electronics', 'market_cap_b': 2000.0}}
    ctx = build_us_context(
        'sp500+ndx',
        str(dates[250].date()),
        str(dates[-1].date()),
        preloaded_data=preloaded,
        preloaded_info=info,
    )
    # 手动把 tradable_pool 限制为 AAPL
    ctx.tradable_pool = {'AAPL': preloaded['AAPL']}
    params = snapshot_us_default_params({'max_positions': 4, 'position_pct': 0.25, 'cash_reserve_pct': 0.0})
    bundle = build_engine_bundle(
        'us',
        'rs_momentum',
        params=params,
        plugins={'panic_bullet': {'enabled': True, 'reserve_pct': 0.10, 'tranches': 3, 'min_interval_days': 5}},
    )
    state = PortfolioState(cash=100_000.0, bullet=BulletState(enabled=True, reserve_pct=0.10))
    engine = DailyPortfolioEngine()
    target_dates = [d for d in dates[252:]]
    res, _ = engine.run_range(target_dates, state, ctx, bundle)

    fills = [f for r in res for f in r.fills]
    bullet_buys = [f for f in fills if f.sleeve == 'bullet' and f.action == 'BUY']
    bullet_sells = [f for f in fills if f.sleeve == 'bullet' and f.action == 'SELL']

    # 空闲时子弹池应占 10%（约 10,000），分 3 批间隔 >= 5 交易日买入 SPY，VIX < 20 后全部卖出
    assert len(bullet_buys) == 3
    assert all(f.symbol == 'SPY' for f in bullet_buys)
    assert all(f.symbol != '^VIX' for f in fills)

    d_idx = [dates.get_loc(pd.Timestamp(f.trade_date)) for f in bullet_buys]
    assert d_idx[1] - d_idx[0] >= 5
    assert d_idx[2] - d_idx[1] >= 5

    assert len(bullet_sells) == 1
    assert bullet_sells[0].symbol == 'SPY'
    assert bullet_sells[0].shares == sum(f.shares for f in bullet_buys)
    # 退出后恢复空闲再平衡，bullet.cash 回到约 10% 净值且主现金 >= 0
    last_snap = res[-1].snapshot
    assert state.cash >= 0
    assert abs(last_snap.bullet_cash - last_snap.net_liquidation * 0.10) < 20.0


def test_panic_bullet_max_hold_120_days_exit():
    dates = pd.bdate_range('2024-01-02', periods=410)
    n = len(dates)
    spy_c = np.full(n, 120.0)
    spy_c[255:265] = 98.0   # 触发回撤 -18.3% <= -15%
    spy_c[265:] = 105.0
    vix_c = np.full(n, 25.0)
    vix_c[:255] = 16.0
    vix_c[255:262] = 36.0   # 触发第 1 批买入，之后 VIX 一直保持在 25 (>=20)，必须靠满 120 交易日退出

    preloaded = {
        'SPY': _make_ohlcv(dates, spy_c),
        '^VIX': _make_ohlcv(dates, vix_c),
    }
    ctx = build_us_context(
        'sp500+ndx',
        str(dates[252].date()),
        str(dates[-1].date()),
        preloaded_data=preloaded,
        preloaded_info={},
    )
    ctx.tradable_pool = {}
    bundle = build_engine_bundle(
        'us',
        'rs_momentum',
        params=snapshot_us_default_params(),
        plugins={'panic_bullet': {'enabled': True, 'reserve_pct': 0.10, 'max_hold_days': 120}},
    )
    state = PortfolioState(cash=100_000.0, bullet=BulletState(enabled=True, reserve_pct=0.10))
    res, _ = DailyPortfolioEngine().run_range(list(dates[254:]), state, ctx, bundle)
    bullet_buys = [f for r in res for f in r.fills if f.sleeve == 'bullet' and f.action == 'BUY']
    bullet_sells = [f for r in res for f in r.fills if f.sleeve == 'bullet' and f.action == 'SELL']
    assert len(bullet_buys) >= 1
    assert len(bullet_sells) == 1
    assert '120' in bullet_sells[0].reason


def test_cn_light_bear_allows_only_top_5_pct_single_slot():
    dates = pd.bdate_range('2025-01-02', periods=100)
    n = len(dates)
    # 基准持续走熊（20日跌幅 < -8% 且整体下行），保证全程为 bear 状态
    bench_c = 4200.0 * (0.994 ** np.arange(n))
    bench_df = _make_ohlcv(dates, bench_c)

    # 构造 20 只主板股票：前 10 只下跌（拉低市场宽度进入 bear），后 10 只均处于多头突破放量状态且股票 19 RS 最强（前 5% = 1 只）
    stock_data = {}
    names = {}
    for i in range(20):
        code = f'6000{i:02d}'
        names[code] = f'测试股{i}'
        c = np.full(n, 10.0)
        if i < 10:
            c[60:] = np.linspace(9.9, 7.0, n - 60)
            df = _make_ohlcv(dates, c, volume=1_000_000.0)
        else:
            gain = 1.05 + ((i - 10) * 0.02 if i < 19 else 0.80)
            c[:60] = 10.0
            c[60:] = np.linspace(10.05, 10.0 * gain, n - 60)
            df = _make_ohlcv(dates, c, volume=1_000_000.0)
            df.iloc[-15:, df.columns.get_loc('volume')] = 2_000_000.0  # 放量满足 vol_surge
        stock_data[code] = df

    ctx = build_cn_context(
        'main',
        str(dates[65].date()),
        str(dates[-1].date()),
        preloaded_data=stock_data,
        preloaded_bench=bench_df,
        preloaded_names=names,
        filter_stale_tradable=False,
    )
    params = snapshot_cn_default_params('main', {'max_positions': 4, 'position_pct': 0.25})
    engine = DailyPortfolioEngine()

    # 1) strict_zero 模式：全程 bear -> 0 笔交易
    b_strict = build_engine_bundle(
        'cn', 'cn_rs_momentum', universe='main', params=params,
        plugins={'cn_regime': {'bear_mode': 'strict_zero', 'force_flat_in_bear': False}},
        names=names,
    )
    res_strict, _ = engine.run_range(list(dates[70:]), PortfolioState(cash=100_000.0), ctx, b_strict)
    assert sum(len(r.fills) for r in res_strict) == 0

    # 2) light_bear 模式：bear 允许最多 1 槽，且只允许 RS 前 5%（600019）
    b_light = build_engine_bundle(
        'cn', 'cn_rs_momentum', universe='main', params=params,
        plugins={'cn_regime': {'bear_mode': 'light_bear', 'force_flat_in_bear': False}},
        names=names,
    )
    state_light = PortfolioState(cash=100_000.0)
    res_light, _ = engine.run_range(list(dates[70:]), state_light, ctx, b_light)
    buys_light = [f for r in res_light for f in r.fills if f.action == 'BUY']
    assert len(buys_light) >= 1
    assert all(f.symbol == '600019' for f in buys_light)
    assert max(r.snapshot.positions_count for r in res_light) <= 1

    # 3) light_bear + force_flat_in_bear=True：强制避险清仓，不开新仓
    b_flat = build_engine_bundle(
        'cn', 'cn_rs_momentum', universe='main', params=params,
        plugins={'cn_regime': {'bear_mode': 'light_bear', 'force_flat_in_bear': True}},
        names=names,
    )
    res_flat, _ = engine.run_range(list(dates[70:]), PortfolioState(cash=100_000.0), ctx, b_flat)
    assert sum(len(r.fills) for r in res_flat) == 0


def test_incremental_step_equals_continuous_run_range():
    dates = pd.bdate_range('2025-01-02', periods=95)
    n = len(dates)
    bench_df = _make_ohlcv(dates, np.linspace(3500.0, 4200.0, n))
    stock_data = {}
    names = {}
    for i in range(6):
        code = f'6001{i:02d}'
        names[code] = f'股{i}'
        c = np.linspace(10.0, 14.0 + i * 0.5, n)
        df = _make_ohlcv(dates, c, volume=1_000_000.0)
        df.iloc[65:, df.columns.get_loc('volume')] = 2_000_000.0
        stock_data[code] = df

    ctx = build_cn_context(
        'main', str(dates[65].date()), str(dates[-1].date()),
        preloaded_data=stock_data, preloaded_bench=bench_df, preloaded_names=names,
        filter_stale_tradable=False,
    )
    params = snapshot_cn_default_params('main', {'max_positions': 3, 'position_pct': 0.30, 'rebalance_days': 5})
    bundle = build_engine_bundle(
        'cn', 'cn_rotation', universe='main', params=params,
        plugins={'cn_regime': {'bear_mode': 'off'}}, names=names,
    )
    engine = DailyPortfolioEngine()
    run_dates = list(dates[68:])

    s_cont = PortfolioState(cash=100_000.0)
    res_cont, prep = engine.run_range(run_dates, s_cont, ctx, bundle)

    s_inc = PortfolioState(cash=100_000.0)
    res_inc = []
    for d in run_dates:
        r_one, prep = engine.run_range([d], s_inc, ctx, bundle, prepared=prep, initial_rebalance=False)
        res_inc.extend(r_one)

    assert [(f.trade_date, f.symbol, f.action, f.shares) for r in res_cont for f in r.fills] == \
           [(f.trade_date, f.symbol, f.action, f.shares) for r in res_inc for f in r.fills]
    assert res_cont[-1].snapshot.net_liquidation == res_inc[-1].snapshot.net_liquidation


def test_us_fund_max_de_default_ratio_and_trading_day_time_stop():
    from core.engine.plugins import USLayeredExitPlugin, _is_us_symbol_allowed
    from core.engine.types import MarketContext, PositionState, RegimeDecision

    # 1) D/E 默认门槛应为小数比值 2.0（200%），3.5（350%）必须被过滤
    info = {'HIGH_DE': {'debt_to_equity': 3.5, 'roe': 0.2, 'revenue_growth': 0.1}}
    assert not _is_us_symbol_allowed('HIGH_DE', info, {'fund_filter_enabled': True})

    # 2) TIME_STOP_DAYS=20 必须按交易日计算（持仓 15 个交易日 = 21 个日历日不应提前触发）
    dates = pd.bdate_range('2026-01-05', periods=30)
    df = _make_ohlcv(dates, np.full(30, 100.0))
    ctx = MarketContext(
        market='us', universe='sp500', bench_symbol='SPY', bench_name='SPY',
        bench_df=df, bench_close=df['close'], all_dates=dates,
        stock_data={'AAA': df}, tradable_pool={'AAA': df},
        atr_series={}, ema21_series={}, vix_close=pd.Series(dtype=float),
        breadth_series=pd.Series(dtype=float), mss_series=pd.Series(dtype=float),
        spy_rolling_ret=pd.Series(dtype=float), spy_252d_dd=pd.Series(dtype=float),
        cn_regime_df=None, names={'AAA': 'AAA'}, sector_map={}, industry_map={}, info_map={},
    )
    pos = PositionState(
        symbol='AAA', sleeve='main', name='AAA', shares=10, avg_cost=100.0,
        buy_commission=0.35, entry_date=str(dates[0].date()), peak_price=100.0,
    )
    state = PortfolioState(cash=10_000.0, positions={('AAA', 'main'): pos})
    reg = RegimeDecision(state='neutral', score=0.0, allow_new=True, eff_max_pos=6, eff_trail_activate=0.12, eff_trail_pct=-0.08)
    plugin = USLayeredExitPlugin()
    params = {'time_stop_days': 20, 'time_stop_min_return': 0.05, 'stop_loss_pct': -0.15}

    # 第 15 个交易日（约 21 个日历日）：未满 20 交易日，不触发
    assert 'AAA' not in plugin.check_exits(dates[15], state, reg, ctx, {}, params, {})
    # 第 20 个交易日：满 20 交易日且收益 0% < 5%，触发时间止损
    assert plugin.check_exits(dates[20], state, reg, ctx, {}, params, {}).get('AAA') == '时间止损'


def test_cn_guarded_bear_blocks_crash_brake_but_allows_slow_bear_top10():
    dates = pd.bdate_range('2025-01-02', periods=120)
    n = len(dates)
    # 70..95 温和慢跌（20日跌幅约 -4%，处于 bear 但 brake=False）；96..119 急跌超 -12%（触发 brake=True）
    bench_c = np.linspace(4000.0, 4050.0, n)
    bench_c[60:96] = np.linspace(4020.0, 3850.0, 36)
    bench_c[96:] = np.linspace(3800.0, 3250.0, n - 96)
    bench_df = _make_ohlcv(dates, bench_c)

    stock_data = {}
    names = {}
    for i in range(10):
        code = f'6002{i:02d}'
        names[code] = f'测试{i}'
        if i < 8:
            c = np.linspace(12.0, 8.5, n)
            df = _make_ohlcv(dates, c, volume=1_000_000.0)
        else:
            gain = 1.60 if i == 9 else 1.20
            c = np.linspace(10.0, 10.0 * gain, n)
            df = _make_ohlcv(dates, c, volume=1_000_000.0)
            df.iloc[65:, df.columns.get_loc('volume')] = 2_200_000.0
        stock_data[code] = df

    ctx = build_cn_context(
        'main', str(dates[65].date()), str(dates[-1].date()),
        preloaded_data=stock_data, preloaded_bench=bench_df, preloaded_names=names,
        filter_stale_tradable=False,
    )
    params = snapshot_cn_default_params('main', {'max_positions': 4, 'position_pct': 0.25})
    b_guarded = build_engine_bundle(
        'cn', 'cn_rs_momentum', universe='main', params=params,
        plugins={'cn_regime': {'bear_mode': 'guarded_bear', 'force_flat_in_bear': False}},
        names=names,
    )
    # 慢跌 bear 期（未熔断）：允许最多 1 槽且只选前 10% 龙头 600209
    slow_day = dates[85]
    assert str(ctx.cn_regime_df.loc[slow_day, 'state']) == 'bear'
    assert not bool(ctx.cn_regime_df.loc[slow_day, 'brake'])
    dec_slow = b_guarded.regime.evaluate(slow_day, ctx, b_guarded.params)
    assert dec_slow.allow_new is True
    assert dec_slow.eff_max_pos == 1
    assert dec_slow.max_rs_percentile == 0.10

    # 急跌熔断期（brake=True）：guarded_bear 必须立即熔断阻断新开仓
    crash_day = dates[115]
    assert bool(ctx.cn_regime_df.loc[crash_day, 'brake'])
    dec_crash = b_guarded.regime.evaluate(crash_day, ctx, b_guarded.params)
    assert dec_crash.allow_new is False
    assert dec_crash.eff_max_pos == 0


def test_cn_n_wave_strategy_signal_and_support_violation():
    from strategies.cn_n_wave import CNNWaveStrategy

    dates = pd.bdate_range('2025-01-02', periods=90)
    bench_s = pd.Series(np.linspace(3800.0, 3900.0, 90), index=dates)

    # 构造标准首板 + 缩量不破开盘价 + 放量反包突破
    c = np.linspace(10.0, 11.2, 90)
    o = c * 0.995
    h = c * 1.01
    l = c * 0.99
    v = np.full(90, 1_000_000.0)

    # 第 75 天：放量真换手首板 (+10%，开盘 11.05 -> 收盘 12.15，成交量 2.5M)
    c[74] = 11.05
    o[75] = 11.10
    l[75] = 11.05
    c[75] = 12.15
    h[75] = 12.16
    v[75] = 2_500_000.0

    # 第 76~78 天：缩量回踩整理，最低收盘 11.55 >= 首板开盘价 11.10，且成交量缩至 1.0M (40% <= 60%)
    o[76:79] = [12.05, 11.80, 11.65]
    c[76:79] = [11.85, 11.60, 11.70]
    h[76:79] = [12.10, 11.90, 11.80]
    l[76:79] = [11.75, 11.50, 11.55]
    v[76:79] = [1_400_000.0, 1_100_000.0, 950_000.0]

    # 第 79 天：放量真阳反包突破 (+5.1% 未封涨停，收盘 12.30 >= 12.15，量 1.6M >= 1.15 * 0.95M)
    o[79] = 11.75
    l[79] = 11.72
    c[79] = 12.30
    h[79] = 12.40
    v[79] = 1_600_000.0

    df_ok = pd.DataFrame({'open': o, 'high': h, 'low': l, 'close': c, 'volume': v}, index=dates)
    strat = CNNWaveStrategy(board='main', entry_mode='auto')
    strat.set_benchmark(bench_s)
    sig_ok = strat.generate_signals(df_ok)
    assert bool(sig_ok.iloc[75]['is_gene']) is True
    assert int(sig_ok.iloc[79]['signal']) == 1
    assert int(sig_ok.iloc[79]['gene_lag']) == 4
    assert sig_ok.iloc[79]['n_entry_tag'] == '放量反包'

    # 若第 77 天收盘跌破首板开盘价 11.10（主力成本底线失守），第 79 天绝不能触发信号
    df_broken = df_ok.copy()
    df_broken.iloc[77, df_broken.columns.get_loc('close')] = 10.95
    sig_broken = strat.generate_signals(df_broken)
    assert int(sig_broken.iloc[79]['signal']) == 0
