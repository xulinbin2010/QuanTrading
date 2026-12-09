"""因子看板服务层：封装 DataStore + 因子计算 + 基本面数据"""
from __future__ import annotations
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import time
import math
import threading
import pandas as pd
from datetime import date, datetime, timedelta
import config

from core import data_store as _data_store           # noqa: F401
from core import market_calendar as _market_calendar
from core import universe as _universe               # noqa: F401
from core import earnings as _earnings               # noqa: F401
from strategies import rs_momentum as _rs_momentum   # noqa: F401


def _clean_floats(obj):
    """递归将 nan/inf/-inf 替换为 None，确保结果可 JSON 序列化。
    yfinance 会返回 float('nan') 而非 None，直接序列化会报 ValueError。
    """
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _clean_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_floats(v) for v in obj]
    return obj


# ── 缓存（factor scan 结果，TTL 1 小时）─────────────────────
# 双层：内存缓存(同进程快速命中) + 文件缓存(跨进程共享，供定时任务预热)。
# 定时任务在子进程跑 scan，写入文件缓存；web server 进程读文件即可秒出，
# 不必等用户点开页面时现场跑。
import json
from pathlib import Path

_scan_cache: dict = {}         # key: universe, value: {ts, data}
_scan_running: dict[str, bool] = {}   # 正在后台扫描的 universe
_scan_errors: dict[str, str] = {}
_scan_lock = threading.Lock()
CACHE_TTL = 3600               # 秒
_CACHE_DIR = Path(__file__).resolve().parents[2] / 'data'


def _cache_file(universe: str) -> Path:
    return _CACHE_DIR / f'.factor_scan_{universe}.json'


def _read_file_cache(universe: str) -> dict | None:
    """读取最近成功结果（含过期结果），刷新失败时仍可展示。"""
    fp = _cache_file(universe)
    if not fp.exists():
        return None
    try:
        with open(fp, encoding='utf-8') as f:
            entry = json.load(f)
    except Exception:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get('data'), dict):
        return None
    _scan_cache[universe] = entry   # 回灌内存，下次走快速路径
    return entry


def _write_file_cache(universe: str, entry: dict) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with open(_cache_file(universe), 'w', encoding='utf-8') as f:
            json.dump(entry, f, ensure_ascii=False)
    except Exception:
        pass


def _current_spy_sig() -> tuple[str | None, int | None]:
    """返回本地 SPY.parquet 的 (最新日期ISO, mtime_ns)，用于判定本地行情版本是否变化。"""
    try:
        spy_path = _data_store.DataStore().stocks_dir / 'SPY.parquet'
        if not spy_path.exists():
            return None, None
        mtime_ns = spy_path.stat().st_mtime_ns
        last_dt = _data_store.DataStore._peek_last_date(spy_path)
        return (last_dt.isoformat() if last_dt else None), mtime_ns
    except Exception:
        return None, None


def _cache_valid(universe: str) -> bool:
    entry = _scan_cache.get(universe)
    if entry is None:
        entry = _read_file_cache(universe)
    elif 'spy_sig' not in entry and time.time() - entry.get('ts', 0) >= CACHE_TTL:
        entry = _read_file_cache(universe) or entry
    if entry is None:
        return False
    data = entry.get('data') or {}
    if 'universe_count' not in data or len(data.get('rows', [])) < data.get('total', 0):
        return False
    if 'spy_sig' in entry:
        return list(entry['spy_sig']) == list(_current_spy_sig())
    return time.time() - entry.get('ts', 0) < CACHE_TTL


def invalidate_cache(universe: str = None):
    if universe:
        _scan_cache.pop(universe, None)
        _cache_file(universe).unlink(missing_ok=True)
    else:
        _scan_cache.clear()
        for fp in _CACHE_DIR.glob('.factor_scan_*.json'):
            fp.unlink(missing_ok=True)


# ── 注册表 API ─────────────────────────────────────────────

def get_factor_registry() -> list[dict]:
    """返回所有已注册因子的元数据 + 当前启用状态 + 当前 DB 参数覆盖值"""
    from strategies.factors.registry import get_registry
    import config

    registry = get_registry()
    result = []
    for key, meta in registry.items():
        # 从 config 读取启用状态（默认取注册表 default_enabled）
        cfg_key = f'FACTOR_{key}_ENABLED'
        enabled = _parse_bool(config.get(cfg_key), meta.default_enabled)

        # 当前 DB 中的参数覆盖（无覆盖时 = 注册表默认值）
        db_params = get_factor_params_from_db(key) if meta.params else {}

        params_info = {
            pname: {
                'default': pdefault,
                'current': db_params.get(pname, pdefault),
                'type':    ptype.__name__,
                'desc':    pdesc,
            }
            for pname, (pdefault, ptype, pdesc) in meta.params.items()
        }
        result.append({
            'key':          meta.key,
            'name':         meta.name,
            'category':     meta.category,
            'data_type':    meta.data_type,
            'signal_type':  meta.signal_type,
            'output_columns': meta.output_columns,
            'params':       params_info,
            'enabled':       enabled,
            'is_dependency': meta.is_dependency,
            'display_only':  meta.display_only,
        })
    return result


def _parse_bool(val, default=False) -> bool:
    """正确解析 DB 中存储的布尔字符串（避免 bool('False') == True 的陷阱）"""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).lower() in ('true', '1', 'yes')


def get_factor_params_from_db(key: str) -> dict:
    """从 DB 读取某因子的参数覆盖值"""
    import config
    from strategies.factors.registry import get_registry
    registry = get_registry()
    meta = registry.get(key)
    if not meta:
        return {}
    params = {pname: pdefault for pname, (pdefault, _, _) in meta.params.items()}
    try:
        import sqlite3
        conn = sqlite3.connect(config.DB_PATH, timeout=2)
        cur = conn.cursor()
        prefix = f'FACTOR_{key}_PARAM_'
        cur.execute("SELECT key, value FROM config_store WHERE key LIKE ?", (prefix + '%',))
        for row_key, row_val in cur.fetchall():
            pname = row_key[len(prefix):]
            if pname in meta.params:
                _, ptype, _ = meta.params[pname]
                try:
                    params[pname] = ptype(row_val)
                except Exception:
                    pass
        conn.close()
    except Exception:
        pass
    return params


# ── 公共数据加载 ───────────────────────────────────────────

def _load_price_map(universe: str, auto_update: bool = False):
    """
    加载股票池价格数据。默认纯本地读取（零网络请求，秒开），
    仅当显式传入 auto_update=True 时才触发增量下载。

    返回：(tickers, price_map, spy_close, stock_info, sources)
      price_map 包含股票 + SPY（rs_score 基准）。
    """
    from core.data_store import DataStore
    from core.market_calendar import is_us_trading_day

    local_only = not auto_update
    tickers = _universe.get_tickers(universe, local_only=local_only)
    sources = _universe.get_universe_sources(universe)
    if not tickers or any(meta.get('source') == 'builtin_stale' for meta in sources.values()):
        raise ValueError('股票池没有完整可用成分来源，请检查在线来源或本地成分缓存')
    end_date = date.today().strftime('%Y-%m-%d')
    start_day = date.today() - timedelta(days=300)
    # 休市日起点永远没有K线，会让DataStore误判历史缺口而反复全量下载。
    while not is_us_trading_day(start_day):
        start_day += timedelta(days=1)
    start_date = start_day.strftime('%Y-%m-%d')

    store = DataStore()
    price_map = store.get(tickers + ['SPY'], start=start_date, end=end_date,
                          min_rows=60, auto_update=auto_update)

    spy_df = price_map.get('SPY')
    spy_close = spy_df['close'] if spy_df is not None else None
    stock_info = _universe.get_stock_info(tickers, local_only=local_only)
    return tickers, price_map, spy_close, stock_info, sources


# ── 扫描全股票池因子 ───────────────────────────────────────

def scan_factors(universe: str = 'sp500', top: int = 100, force: bool = False) -> dict:
    """
    返回股票池内各股最新一天的因子数据（技术 + 基本面），按 rs_score 降序。

    缓存策略：
    - 缓存有效 → 立即返回
    - 缓存过期 → 立即返回旧缓存（含 scanning=True），后台启动刷新
    - 无缓存（首次）→ 立即返回 scanning，客户端轮询
    """
    valid = _cache_valid(universe)
    with _scan_lock:
        # 失败后轮询不自动重试；用户刷新才重新启动，避免永久 loading。
        if (force or (not valid and universe not in _scan_errors)) and not _scan_running.get(universe):
            _scan_errors.pop(universe, None)
            _scan_running[universe] = True
            threading.Thread(target=_run_scan, args=(universe, 0), daemon=True).start()
        entry = _scan_cache.get(universe)
        data = dict(entry['data']) if entry else {'rows': [], 'coverage': {}, 'total': 0}
        data['rows'] = data.get('rows', [])[:top] if top else data.get('rows', [])
        data['returned_count'] = len(data['rows'])
        data['scanning'] = bool(_scan_running.get(universe))
        data['error'] = _scan_errors.get(universe)
        data['status'] = 'scanning' if data['scanning'] else ('error' if data['error'] else 'ready')
        return data


def _run_scan(universe: str, top: int) -> None:
    """失败保留上次成功结果，并给轮询返回终态。"""
    try:
        result = _do_scan(universe, top)
        entry = {'ts': time.time(), 'spy_sig': list(_current_spy_sig()), 'data': result}
        _scan_cache[universe] = entry
        _write_file_cache(universe, entry)
    except Exception as exc:
        _scan_errors[universe] = str(exc) or type(exc).__name__
    finally:
        with _scan_lock:
            _scan_running.pop(universe, None)


def _do_scan(universe: str, top: int, auto_update: bool = False) -> dict:
    """
    同步扫描全股票池，返回结果 dict。

    返回格式：
    {
        'rows': [...],
        'coverage': {'rs_score': {'total': 500, 'valid': 498, 'pct': 99.6}, ...},
        'total': N,
    }
    """
    from strategies.rs_momentum import RSMomentum
    import config

    earnings_avoid_enabled = _parse_bool(config.get('FACTOR_earnings_avoid_ENABLED'))
    earnings_avoid_days    = int(config.get('EARNINGS_AVOID_DAYS') or 2)
    earnings_cache: dict   = {}

    started = time.monotonic()
    if auto_update:
        tickers, price_map, spy_close, stock_info, sources = _load_price_map(universe, auto_update=True)
    else:
        tickers, price_map, spy_close, stock_info, sources = _load_price_map(universe)
    if spy_close is None or spy_close.dropna().empty:
        raise ValueError('SPY 行情缺失，无法生成有效 RS 排名')

    if earnings_avoid_enabled:
        from core.earnings import prefetch_earnings
        earnings_cache = prefetch_earnings(tickers)

    rs_params = get_factor_params_from_db('rs_score')
    from strategies.factors.rs_score import _parse_weights
    windows = _parse_weights(str(rs_params.get('weights', '') or ''))
    min_period = min(p for p, _ in windows) if windows else int(rs_params.get('period', 63))
    if len(spy_close.dropna()) <= min_period:
        raise ValueError('SPY 行情不足，无法生成有效 RS 排名')
    strategy = RSMomentum(
        rs_period=int(rs_params.get('period', 63)),
        rs_weights=str(rs_params.get('weights', '') or ''),
        vol_shrink_ratio=float(config.get('VOL_SHRINK_RATIO') or 0.7),
    )
    if spy_close is not None:
        strategy.set_spy(spy_close)

    rows = []
    total_scanned = 0
    for sym in tickers:
        if _universe.is_non_tradable_symbol(sym):
            continue
        df = price_map.get(sym)
        if df is None or len(df) < 60:
            continue
        try:
            sig_df = strategy.generate_signals(df)
            last   = sig_df.iloc[-1]
            info   = stock_info.get(sym, {})

            row = {
                "symbol":        sym,
                "close":         round(float(last['close']), 2),
                "rs_score":      round(float(last.get('rs_score', 0)), 4),
                "vol_ratio":     round(float(last['volume'] / last['vol_ma20']), 2)
                                 if last.get('vol_ma20') else 0,
                "breakout":      bool(last.get('breakout', False)),
                "vol_surge":     bool(last.get('vol_surge', False)),
                "uptrend":       bool(last.get('uptrend', False)),
                "not_crashed":   bool(last.get('not_crashed', True)),
                "signal":        int(last.get('signal', 0)),
                "as_of":         (str(sig_df.index[-1].date())
                                  if hasattr(sig_df.index[-1], 'date')
                                  else str(sig_df.index[-1])[:10]),
                "market_cap_b":  info.get('market_cap_b'),
                "industry":      info.get('industry'),
                "sector":        info.get('sector'),
                "revenue_growth":  info.get('revenue_growth'),
                "earnings_growth": info.get('earnings_growth'),
                "roe":             info.get('roe'),
                "debt_to_equity":  info.get('debt_to_equity'),
                "fcf_yield":       _compute_fcf_yield(info),
                "pe_ratio":        info.get('pe_ratio'),
                "pb_ratio":        info.get('pb_ratio'),
                "earnings_safe": (
                    _earnings_safe(sym, earnings_cache, earnings_avoid_days)
                    if earnings_avoid_enabled else None
                ),
            }
            if not math.isfinite(row['rs_score']):
                continue
            total_scanned += 1
            rows.append(row)
        except Exception:
            continue

    if not rows:
        raise ValueError(f'股票池 {len(tickers)} 只均未获得有效行情/RS 数据')
    rows.sort(key=lambda x: x['rs_score'], reverse=True)
    top_rows = rows[:top] if top else rows

    factor_cols = [
        'rs_score', 'vol_ratio', 'breakout', 'vol_surge', 'uptrend', 'not_crashed',
        'revenue_growth', 'earnings_growth', 'roe', 'debt_to_equity',
        'fcf_yield', 'pe_ratio', 'pb_ratio',
    ]
    n = len(rows)
    coverage = {
        col: {
            'total': len(tickers),
            'valid': sum(1 for r in rows if r.get(col) is not None),
            'pct':   round(sum(1 for r in rows if r.get(col) is not None) / len(tickers) * 100, 1) if tickers else 0,
        }
        for col in factor_cols
    }

    spy_last_idx = spy_close.dropna().index.max()
    spy_as_of_date = spy_last_idx.date() if hasattr(spy_last_idx, 'date') else pd.Timestamp(spy_last_idx).date()
    target_closed_day = _market_calendar.last_closed_us_trading_day()
    lag_trading_days = _market_calendar.count_us_trading_days_between(spy_as_of_date, target_closed_day)
    market_status = _market_calendar.get_us_market_status()

    return _clean_floats({'rows': top_rows, 'coverage': coverage, 'total': n,
        'universe_count': len(tickers), 'scanned_count': total_scanned,
        'uncovered_count': len(tickers) - total_scanned, 'returned_count': len(top_rows),
        'data_as_of': spy_as_of_date.isoformat(),
        'target_date': target_closed_day.isoformat(),
        'lag_trading_days': lag_trading_days,
        'market_status': market_status,
        'updated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'elapsed_seconds': round(time.monotonic() - started, 2),
        'sources': sources})


def _compute_fcf_yield(info: dict) -> float | None:
    fcf = info.get('free_cashflow')
    mc  = info.get('market_cap_b')
    try:
        if fcf is not None and mc is not None and float(mc) > 0:
            v = float(fcf) / (float(mc) * 1e9)
            return round(v, 4) if math.isfinite(v) else None
    except (TypeError, ValueError):
        pass
    return None


def _earnings_safe(
    symbol: str,
    earnings_cache: dict,
    within_days: int,
) -> bool | None:
    """根据预取的财报缓存判断当前是否临近财报。True=安全，False=临近财报。"""
    from datetime import date, timedelta
    ed = earnings_cache.get(symbol)
    if ed is None:
        return None  # 无数据，不确定
    today  = date.today()
    cutoff = today + timedelta(days=within_days)
    return not (today <= ed <= cutoff)


# ── 单股因子时序 ───────────────────────────────────────────

def _compute_ytd(df) -> float | None:
    """年初至今涨跌幅 = 最新收盘 / 去年最后一个交易日收盘 - 1。

    无去年数据时退回今年首个交易日收盘为基准。df 需为 DatetimeIndex 的完整历史。"""
    if df is None or len(df) == 0:
        return None
    try:
        idx = df.index
        cur_year = idx[-1].year
        last_close = float(df['close'].iloc[-1])
        prev = df[idx.year < cur_year]
        if len(prev) > 0:
            base = float(prev['close'].iloc[-1])
        else:
            this_year = df[idx.year == cur_year]
            if len(this_year) < 2:
                return None
            base = float(this_year['close'].iloc[0])
        if base <= 0:
            return None
        return (last_close - base) / base
    except Exception:
        return None


def get_stock_factors(symbol: str, days: int = 120, *, years: int | None = None) -> dict:
    """返回单股 OHLCV + 全因子时序数据"""
    from core.data_store import DataStore
    from strategies.rs_momentum import RSMomentum
    from core.universe import get_stock_info

    today = pd.Timestamp(date.today())
    visible_from = today - pd.DateOffset(years=years) if years is not None else None
    end_date = today.date().isoformat()
    start_date = ((visible_from if visible_from is not None else today - timedelta(days=days))
                  - timedelta(days=200)).date().isoformat()

    store = DataStore()
    price_map = store.get([symbol, 'SPY'], start=start_date, end=end_date,
                          min_rows=60, auto_update=True)

    df = price_map.get(symbol)
    spy_df = price_map.get('SPY')
    if df is None or len(df) < 20:
        raise ValueError(f"股票 {symbol} 数据不足")

    rs_params = get_factor_params_from_db('rs_score')
    strategy = RSMomentum(
        rs_period=int(rs_params.get('period', 63)),
        rs_weights=str(rs_params.get('weights', '') or ''),
        vol_shrink_ratio=float(config.get('VOL_SHRINK_RATIO') or 0.7),
    )
    if spy_df is not None:
        strategy.set_spy(spy_df['close'])

    sig_df = strategy.generate_signals(df)
    # K 线图均线统一用 EMA7/EMA21（在 tail 前算，保留预热数据）；
    # 复用 ma_fast/ma_slow 输出字段，值改为 EMA。策略内部的 MA10>MA20 趋势过滤不受影响。
    sig_df['ema7'] = sig_df['close'].ewm(span=7, adjust=False).mean()
    sig_df['ema21'] = sig_df['close'].ewm(span=21, adjust=False).mean()
    sig_df = sig_df.loc[visible_from:] if visible_from is not None else sig_df.tail(days)

    # 基本面快照
    info = get_stock_info([symbol]).get(symbol, {})
    fundamental = {
        'revenue_growth':  info.get('revenue_growth'),
        'earnings_growth': info.get('earnings_growth'),
        'roe':             info.get('roe'),
        'debt_to_equity':  info.get('debt_to_equity'),
        'fcf_yield':       _compute_fcf_yield(info),
        'pe_ratio':        info.get('pe_ratio'),
        'pb_ratio':        info.get('pb_ratio'),
    }

    def _fmt(v):
        if hasattr(v, 'item'):
            v = v.item()
        if v is None:
            return None
        if isinstance(v, float) and (v != v or v == float('inf') or v == float('-inf')):
            return None
        return v

    ohlcv = []
    factors_list = []
    for idx, row in sig_df.iterrows():
        d = str(idx.date()) if hasattr(idx, 'date') else str(idx)[:10]
        ohlcv.append({
            "date": d,
            "open": _fmt(round(float(row['open']), 2)),
            "high": _fmt(round(float(row['high']), 2)),
            "low":  _fmt(round(float(row['low']),  2)),
            "close": _fmt(round(float(row['close']), 2)),
            "volume": int(row['volume']),
        })
        vol_ma20 = row.get('vol_ma20')
        vol_ratio = None
        if pd.notna(vol_ma20) and float(vol_ma20) > 0:
            ratio = float(row['volume']) / float(vol_ma20)
            vol_ratio = _fmt(round(ratio, 2))
        factors_list.append({
            "date": d,
            "rs_score": _fmt(row.get('rs_score')),
            "breakout": bool(row.get('breakout', False)),
            "vol_surge": bool(row.get('vol_surge', False)),
            "uptrend": bool(row.get('uptrend', False)),
            "not_crashed": bool(row.get('not_crashed', True)),
            "vol_ratio": vol_ratio,
            "ma_fast": _fmt(row.get('ema7')),
            "ma_slow": _fmt(row.get('ema21')),
            "atr14": _fmt(row.get('atr14')),
            "signal": int(row.get('signal', 0)),
        })

    return {
        "symbol": symbol,
        "industry": info.get('industry'),
        "sector": info.get('sector'),
        "ytd": _fmt(_compute_ytd(df)),   # 年初至今涨跌幅（用完整 df,基准=去年最后收盘）
        "ohlcv": ohlcv,
        "factors": factors_list,
        "fundamental": fundamental,
    }


# CLI 入口（供 scheduler 定时预热市场扫描缓存）：
#   uv run python -m web.services.factor_svc --universe sp500+ndx --top 50
if __name__ == '__main__':
    import argparse
    import logging

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    _p = argparse.ArgumentParser(description='预热市场扫描因子缓存')
    _p.add_argument('--universe', default='sp500+ndx', help='股票池(默认 sp500+ndx)')
    _p.add_argument('--top', type=int, default=50, help='输出前 N(默认 50)')
    _p.add_argument('--update', action='store_true', help='扫描前先联网增量更新行情')
    _args = _p.parse_args()

    _entry = {
        'ts': time.time(),
        'spy_sig': list(_current_spy_sig()),
        'data': _do_scan(_args.universe, _args.top, auto_update=_args.update),
    }
    if _args.update:
        _entry['spy_sig'] = list(_current_spy_sig())
    _scan_cache[_args.universe] = _entry
    _write_file_cache(_args.universe, _entry)
    print(f"[factor_svc] 预热完成 universe={_args.universe} "
          f"rows={len(_entry['data'].get('rows', []))} total={_entry['data'].get('total')}")
