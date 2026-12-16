"""A 股分板块选股扫描与单股 K 线详情服务（纯本地 Parquet 驱动，秒级响应）。"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from core.cn_data_store import AStockDataStore
from core.cn_market import classify_cn_board, get_board_config, is_cn_tradable_code, normalize_cn_code
from core.cn_regime import latest_cn_regime_snapshot
from core.cn_universe import get_cn_names, get_cn_tickers, get_cn_universe_meta
from strategies.cn_n_wave import CNNWaveStrategy
from strategies.cn_rotation import compute_rotation_scores
from strategies.cn_rs_momentum import CNRsMomentumStrategy

_ROOT = Path(__file__).resolve().parents[2]
_CACHE_DIR = _ROOT / 'data'
_scan_cache: dict[str, dict] = {}
_scan_lock = threading.Lock()
_CACHE_TTL = 1800


def _clean(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def _cache_file(board: str) -> Path:
    return _CACHE_DIR / f'.cn_scan_{board}.json'


def invalidate_cn_scan_cache(board: str | None = None) -> None:
    with _scan_lock:
        if board:
            _scan_cache.pop(board, None)
            _cache_file(board).unlink(missing_ok=True)
        else:
            _scan_cache.clear()
            for fp in _CACHE_DIR.glob('.cn_scan_*.json'):
                fp.unlink(missing_ok=True)


def _bench_sig(board: str) -> str | None:
    bcfg = get_board_config(board)
    last_d = AStockDataStore().peek_last_date(f'_idx_{bcfg["benchmark"]}')
    return f'{last_d.isoformat()}:v3' if last_d else None


def scan_cn_board(board: str = 'main', top: int = 0, force: bool = False) -> dict:
    """扫描指定 A 股板块的最新 RS 趋势动量信号、周期轮动评分与大盘温度。"""
    bcfg = get_board_config(board)
    sig = _bench_sig(board)

    if not force:
        with _scan_lock:
            mem = _scan_cache.get(board)
        if mem and mem.get('bench_sig') == sig and (time.time() - mem.get('ts', 0) < _CACHE_TTL):
            data = dict(mem['data'])
            rows = data.get('rows', [])
            data['rows'] = rows[:top] if top > 0 else rows
            return data
        fp = _cache_file(board)
        if fp.exists():
            try:
                disk = json.loads(fp.read_text(encoding='utf-8'))
                if disk.get('bench_sig') == sig and isinstance(disk.get('data'), dict):
                    with _scan_lock:
                        _scan_cache[board] = disk
                    data = dict(disk['data'])
                    rows = data.get('rows', [])
                    data['rows'] = rows[:top] if top > 0 else rows
                    return data
            except Exception:
                pass

    started = time.monotonic()
    store = AStockDataStore()
    start_str = (date.today() - timedelta(days=360)).strftime('%Y-%m-%d')
    bench_df = store.get_index(bcfg['benchmark'], start=start_str, auto_update=False)
    if bench_df is None or bench_df.empty:
        raise ValueError(f'{bcfg["benchmark_name"]} 本地行情缺失，请先点击「检查补齐」')

    tickers = get_cn_tickers(board, local_only=True)
    names = get_cn_names(tickers, local_only=True)
    price_map = store.get(tickers, start=start_str, min_rows=65, auto_update=False)

    # 严格隔离当前板块 + 剔除 ST + 过滤停牌/断档过期数据（末日落后基准超 10 日历日不参与当日信号与宽度）
    bench_close = bench_df['close'].astype(float)
    eval_date = bench_close.index[-1]
    stale_cutoff = eval_date - pd.Timedelta(days=10)
    stock_data = {
        c: df for c, df in price_map.items()
        if (
            classify_cn_board(c) == board
            and is_cn_tradable_code(c, names.get(c))
            and not df.empty
            and df.index[-1] >= stale_cutoff
        )
    }

    close_cols = {c: df['close'] for c, df in stock_data.items() if len(df) >= 60}
    if close_cols:
        mat = pd.DataFrame(close_cols).reindex(bench_close.index).ffill()
        breadth_series = (mat > mat.rolling(60).mean()).mean(axis=1)
    else:
        breadth_series = pd.Series(0.5, index=bench_close.index)

    dflt = bcfg['defaults']
    regime = latest_cn_regime_snapshot(
        bench_close,
        breadth_series,
        bench_name=bcfg['benchmark_name'],
        bear_brake_pct=float(dflt['bear_brake_pct']),
    )

    strat = CNRsMomentumStrategy(
        rs_period=int(dflt['rs_period']),
        avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
    )
    strat.set_benchmark(bench_close)

    n_strat = CNNWaveStrategy(
        board=board,
        entry_mode='auto',
        rs_period=int(dflt['rs_period']),
        avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
    )
    n_strat.set_benchmark(bench_close)

    # 轮动评分（取最新共同截面日）
    rot_list = compute_rotation_scores(
        stock_data,
        bench_close,
        eval_date=eval_date,
        avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
        names=names,
    )
    rot_map = {r['symbol']: (idx + 1, r) for idx, r in enumerate(rot_list)}

    rows: list[dict] = []
    for code, df in stock_data.items():
        try:
            sig_df = strat.generate_signals(df)
            last = sig_df.iloc[-1]
            n_df = n_strat.generate_signals(df)
            n_last = n_df.iloc[-1]
            rot_rank, rot_item = rot_map.get(code, (None, {}))
            rows.append({
                'symbol': code,
                'name': names.get(code, code),
                'board': board,
                'close': round(float(last['close']), 2),
                'daily_ret': round(float(last['daily_ret']), 4),
                'rs_score': round(float(last['rs_score']), 4),
                'vol_ratio': round(float(last['vol_ratio']), 2),
                'breakout': bool(last['breakout']),
                'vol_surge': bool(last['vol_surge']),
                'uptrend': bool(last['uptrend']),
                'not_crashed': bool(last['not_crashed']),
                'not_limit_up': bool(last['not_limit_up']),
                'signal': int(last['signal']),
                'n_wave_signal': int(n_last['signal']),
                'n_wave_lag': int(n_last['gene_lag']),
                'n_wave_watch_lag': int(n_last['watch_lag']),
                'n_wave_tag': str(n_last['n_entry_tag']),
                'n_wave_score': round(float(n_last['rank_score']), 4),
                'rotation_score': rot_item.get('composite'),
                'rotation_rank': rot_rank,
                'rs_5d': rot_item.get('rs_5d'),
                'rs_20d': rot_item.get('rs_20d'),
                'trend_r2': rot_item.get('trend_r2'),
                'as_of': str(pd.Timestamp(sig_df.index[-1]).date()),
            })
        except Exception:
            continue

    rows.sort(key=lambda r: (r['signal'] != 1, -(r['rs_score'] or -999.0)))
    elapsed = round(time.monotonic() - started, 2)
    result = {
        'board': board,
        'board_name': bcfg['name'],
        'benchmark': bcfg['benchmark'],
        'benchmark_name': bcfg['benchmark_name'],
        'limit_pct': bcfg['limit_pct'],
        'universe_count': len(tickers),
        'total_scanned': len(rows),
        'buy_count': sum(1 for r in rows if r['signal'] == 1),
        'n_wave_count': sum(1 for r in rows if r.get('n_wave_signal') == 1),
        'n_wave_watch_count': sum(1 for r in rows if r.get('n_wave_signal') != 1 and (r.get('n_wave_watch_lag') or 0) > 0),
        'as_of': str(pd.Timestamp(eval_date).date()),
        'elapsed_seconds': elapsed,
        'source_meta': get_cn_universe_meta(board),
        'regime': regime,
        'rows': rows,
    }

    entry = {'ts': time.time(), 'bench_sig': sig, 'data': result}
    with _scan_lock:
        _scan_cache[board] = entry
    try:
        from core.io_utils import atomic_write_json
        atomic_write_json(_cache_file(board), entry)
    except Exception:
        pass

    out = dict(result)
    out['rows'] = rows[:top] if top > 0 else rows
    return out


def get_cn_stock_detail(code: str, days: int = 120, years: int | None = None) -> dict:
    """单只 A 股 K 线（EMA7 / EMA21）与因子详情，兼容 StockChartModal。"""
    norm = normalize_cn_code(code)
    board = classify_cn_board(norm)
    if board is None:
        raise ValueError(f'{code} 不属于主板/创业板/科创板可交易股票')
    bcfg = get_board_config(board)
    names = get_cn_names([norm], local_only=True)
    name = names.get(norm, norm)

    lookback_days = (years * 365 + 140) if years else (days + 140)
    start_str = (date.today() - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
    store = AStockDataStore()
    data_map = store.get([norm], start=start_str, min_rows=20, auto_update=False)
    df = data_map.get(norm)
    if df is None or df.empty:
        raise ValueError(f'本地暂无 {norm} 日线数据，请先在选股扫描中补齐 {bcfg["name"]} 数据')

    bench_df = store.get_index(bcfg['benchmark'], start=start_str, auto_update=False)
    dflt = bcfg['defaults']
    strat = CNRsMomentumStrategy(
        rs_period=int(dflt['rs_period']),
        avoid_limit_up_pct=float(dflt['avoid_limit_up_pct']),
    )
    if bench_df is not None and not bench_df.empty:
        strat.set_benchmark(bench_df['close'])

    sig_df = strat.generate_signals(df)

    # 截取前端展示窗口
    display_n = int(years * 252) if years else int(days)
    tail_df = sig_df.tail(display_n)

    # 计算 YTD
    ytd = None
    cur_year = tail_df.index[-1].year
    prev_year_bars = df[df.index.year < cur_year]
    if not prev_year_bars.empty:
        base_c = float(prev_year_bars['close'].iloc[-1])
        if base_c > 0:
            ytd = round(float(tail_df['close'].iloc[-1]) / base_c - 1.0, 4)

    ohlcv = []
    factors = []
    for dt, row in tail_df.iterrows():
        d_str = str(pd.Timestamp(dt).date())
        ohlcv.append({
            'date': d_str,
            'open': round(float(row['open']), 2),
            'high': round(float(row['high']), 2),
            'low': round(float(row['low']), 2),
            'close': round(float(row['close']), 2),
            'volume': int(float(row['volume'])),
        })
        factors.append({
            'date': d_str,
            'ma_fast': _clean(round(float(row['ema7']), 2)),
            'ma_slow': _clean(round(float(row['ema21']), 2)),
            'rs_score': _clean(round(float(row['rs_score']), 4)),
            'breakout': bool(row['breakout']),
            'vol_surge': bool(row['vol_surge']),
            'uptrend': bool(row['uptrend']),
            'not_crashed': bool(row['not_crashed']),
            'signal': int(row['signal']),
        })

    return {
        'symbol': norm,
        'board': board,
        'sector': bcfg['name'],
        'industry': f'±{int(bcfg["limit_pct"] * 100)}% 涨跌停 · 基准 {bcfg["benchmark_name"]}',
        'info': {'name': name},
        'ytd': ytd,
        'ohlcv': ohlcv,
        'factors': factors,
        'fundamental': {},
    }
