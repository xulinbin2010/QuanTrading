"""风险温度计：市场环境与组合结构的风险观察信号。

当前包含四个低成本、偏领先的信号：
  1. VIX 期限结构 (VIX / VIX3M)：≥1 倒挂 = 近月恐慌 > 远月 → risk-off
  2. 组合相关性 / 有效持仓数：揭示「假分散」（多只票其实是一个仓）

两者合成一个温度（low/mid/high = 绿/黄/红），多个独立信号共振才升级，避免单点误报。
数据全走 yfinance（DataStore），零额外成本。
"""
from __future__ import annotations
import argparse
import json
import threading
import time
from pathlib import Path
import numpy as np
import pandas as pd
from datetime import date, datetime, timedelta, timezone

from core.data_store import DataStore
from core.universe import get_tickers

CASH_EQUIV = {'SGOV', 'BIL', 'USFR'}
_CACHE_FILE = Path('data/.risk_thermometer_cache.json')
_FEAR_GREED_CACHE_FILE = Path('data/.fear_greed_cache.json')
_CNN_FEAR_GREED_URL = 'https://production.dataviz.cnn.io/index/fearandgreed/graphdata'
_FEAR_GREED_LABELS: dict[str, str] = {
    'extreme fear': '极度恐惧',
    'fear': '恐惧',
    'neutral': '中性',
    'greed': '贪婪',
    'extreme greed': '极度贪婪',
}
_LOCK = threading.Lock()
_FG_LOCK = threading.Lock()
# (disk_mtime, payload)
_MEM_THERMO: tuple[float, dict] | None = None
_MEM_FEAR_GREED: tuple[float, dict] | None = None


def invalidate_cache() -> None:
    """清除内存缓存，下次读取时自动从磁盘重新加载最新风险快照。"""
    global _MEM_THERMO, _MEM_FEAR_GREED
    with _LOCK:
        _MEM_THERMO = None
    with _FG_LOCK:
        _MEM_FEAR_GREED = None


def _disk_mtime() -> float:
    try:
        return _CACHE_FILE.stat().st_mtime if _CACHE_FILE.exists() else 0.0
    except Exception:
        return 0.0


def _read_disk_cache() -> dict | None:
    try:
        raw = json.loads(_CACHE_FILE.read_text(encoding='utf-8'))
        if isinstance(raw, dict) and 'vix_term' in raw:
            return raw
    except Exception:
        pass
    return None


def _write_disk_cache(payload: dict) -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _CACHE_FILE.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(_CACHE_FILE)
    except Exception:
        pass


def _core_index_symbols() -> list[str]:
    """客观大盘核心池（SP500+NDX，仅读本地成分缓存），用于市场广度与龙头相对强度观察。"""
    try:
        return get_tickers('sp500+ndx', local_only=True)
    except Exception:
        return []


# ── 信号 1：VIX 期限结构 ────────────────────────────────────
def _vix_term_structure(auto_update: bool = False) -> dict:
    ds = DataStore()
    start = (date.today() - timedelta(days=200)).strftime('%Y-%m-%d')
    try:
        d = ds.get(['^VIX', '^VIX3M'], start=start, auto_update=auto_update, allow_stale=not auto_update)
    except Exception as e:
        return {'available': False, 'error': str(e)}
    vix, vix3m = d.get('^VIX'), d.get('^VIX3M')
    if vix is None or vix3m is None or len(vix) == 0 or len(vix3m) == 0:
        return {'available': False, 'error': '无 VIX 数据'}

    df = pd.DataFrame({'vix': vix['close'], 'vix3m': vix3m['close']}).dropna()
    df['ratio'] = df['vix'] / df['vix3m']
    last = df.iloc[-1]
    ratio = float(last['ratio'])

    if ratio >= 1.0:
        score, label = 2, '倒挂 · risk-off'
    elif ratio >= 0.95:
        score, label = 1, '走平 · 警惕'
    else:
        score, label = 0, '正常 · contango'

    history = [
        {'date': idx.strftime('%Y-%m-%d'), 'vix': round(float(r.vix), 2),
         'vix3m': round(float(r.vix3m), 2), 'ratio': round(float(r.ratio), 4)}
        for idx, r in df.tail(90).iterrows()
    ]
    return {
        'available': True,
        'vix': round(float(last['vix']), 2),
        'vix3m': round(float(last['vix3m']), 2),
        'ratio': round(ratio, 4),
        'score': score, 'label': label,
        'history': history,
    }


# ── 信号 2：组合相关性 / 有效持仓数 ─────────────────────────
def _get_holdings() -> tuple[list[str], dict[str, float], str]:
    """返回 (symbols, weights_by_mv, source)。
    仅读取本地模拟盘当前持仓（按市值权重）；空仓直接返回 none，不再用无关池充数。"""
    try:
        from web.services.paper_portfolio_svc import get_paper_holdings_for_risk
        syms, weights = get_paper_holdings_for_risk()
        if syms:
            return syms, weights, 'paper'
    except Exception:
        pass
    return [], {}, 'none'


def _portfolio_correlation(lookback: int = 60) -> dict:
    syms, weights, source = _get_holdings()
    if source == 'none' or not syms:
        return {'available': False, 'error': '模拟盘暂无持仓', 'source': 'none'}
    if len(syms) < 2:
        return {'available': False, 'error': '持仓不足 2 只', 'source': source}

    ds = DataStore()
    start = (date.today() - timedelta(days=lookback * 2 + 40)).strftime('%Y-%m-%d')
    rets = {}
    for s in syms:
        try:
            df = ds.get([s], start=start, auto_update=False).get(s)
            if df is not None and len(df) > 5:
                rets[s] = df['close'].pct_change()
        except Exception:
            continue
    if len(rets) < 2:
        return {'available': False, 'error': '可用价格数据不足', 'source': source}

    R = pd.DataFrame(rets).dropna().tail(lookback)
    used = list(R.columns)
    C = R.corr()

    tri = C.values[np.triu_indices_from(C.values, 1)]
    avg_corr = float(np.nanmean(tri))
    max_corr = float(np.nanmax(tri))

    # 有效持仓数(相关性视角)：相关矩阵特征值的熵。完全独立=N，完全同步=1
    eig = np.clip(np.linalg.eigvalsh(C.values), 1e-9, None)
    p = eig / eig.sum()
    enb_corr = float(np.exp(-(p * np.log(p)).sum()))

    # 资金集中度(权重视角)：1/Σw²（HHI 倒数）
    w = np.array([weights.get(s, 1 / len(used)) for s in used])
    w = w / w.sum()
    enb_weight = float(1.0 / np.square(w).sum())

    if avg_corr >= 0.7:
        score, label = 2, '高度同步 · 假分散'
    elif avg_corr >= 0.5:
        score, label = 1, '偏同步'
    else:
        score, label = 0, '尚可'

    return {
        'available': True,
        'source': source,
        'symbols': used,
        'n': len(used),
        'avg_corr': round(avg_corr, 3),
        'max_corr': round(max_corr, 3),
        'enb_corr': round(enb_corr, 2),
        'enb_weight': round(enb_weight, 2),
        'lookback': lookback,
        'matrix': [[round(float(C.iloc[i, j]), 2) for j in range(len(used))]
                   for i in range(len(used))],
        'score': score, 'label': label,
    }


# ── 信号 3 & 4：核心池广度 + 龙头 RS 掉头（单次读盘复用）────
def _breadth_from_map(syms: list[str], data_map: dict[str, pd.DataFrame]) -> dict:
    a50, a20 = {}, {}
    for s in syms:
        df = data_map.get(s)
        if df is None or len(df) < 55:
            continue
        c = df['close']
        a50[s] = (c > c.rolling(50).mean()).astype(float)
        a20[s] = (c > c.rolling(20).mean()).astype(float)
    if len(a50) < 10:
        return {'available': False, 'error': '可用数据不足'}

    b50 = pd.DataFrame(a50).mean(axis=1)
    b20 = pd.DataFrame(a20).mean(axis=1)
    now50 = float(b50.iloc[-1]); prev50 = float(b50.iloc[-6]) if len(b50) > 6 else now50
    now20 = float(b20.iloc[-1]); prev20 = float(b20.iloc[-6]) if len(b20) > 6 else now20
    drop5 = now50 - prev50

    if now50 < 0.40:
        score, label = 2, '内部走弱'
    elif now50 < 0.60 or drop5 <= -0.15:
        score, label = 1, '内部转弱'
    else:
        score, label = 0, '健康'

    hist = [{'date': i.strftime('%Y-%m-%d'), 'ma50': round(float(v), 3)}
            for i, v in b50.tail(90).items()]
    return {
        'available': True, 'n': len(a50),
        'above_ma50': round(now50, 3), 'above_ma50_prev5': round(prev50, 3),
        'above_ma20': round(now20, 3), 'above_ma20_prev5': round(prev20, 3),
        'score': score, 'label': label, 'history': hist,
    }


def _leadership_from_map(
    syms: list[str],
    data_map: dict[str, pd.DataFrame],
    spy_df: pd.DataFrame | None,
) -> dict:
    if spy_df is None or len(spy_df) < 70:
        return {'available': False, 'error': '无 SPY 数据'}
    spc = spy_df['close']

    rows = []
    for s in syms:
        df = data_map.get(s)
        if df is None:
            continue
        m = pd.DataFrame({'c': df['close'], 'spy': spc}).dropna()
        if len(m) < 70:
            continue
        rs63 = (m['c'].iloc[-1] / m['c'].iloc[-64]) / (m['spy'].iloc[-1] / m['spy'].iloc[-64])
        rel10 = (m['c'].iloc[-1] / m['c'].iloc[-11]) / (m['spy'].iloc[-1] / m['spy'].iloc[-11]) - 1
        rows.append((s, float(rs63), float(rel10)))
    if len(rows) < 10:
        return {'available': False, 'error': '可用数据不足'}

    R = pd.DataFrame(rows, columns=['sym', 'rs63', 'rel10']).set_index('sym')
    thr = R['rs63'].quantile(2 / 3)          # 63 日 RS 前 1/3 = 龙头
    leaders = R[R['rs63'] >= thr]
    rolled = leaders[leaders['rel10'] < 0].sort_values('rel10')   # 近 10 日跑输 SPY = 掉头
    frac = len(rolled) / len(leaders) if len(leaders) else 0.0

    if frac >= 0.60:
        score, label = 2, '龙头集体掉头'
    elif frac >= 0.35:
        score, label = 1, '龙头转弱'
    else:
        score, label = 0, '龙头健康'
    return {
        'available': True,
        'n_leaders': int(len(leaders)),
        'rolled_over': int(len(rolled)),
        'frac': round(frac, 3),
        'rolled_symbols': list(rolled.index[:12]),
        'score': score, 'label': label,
    }


def _breadth_and_leadership(auto_update_spy: bool = False) -> tuple[dict, dict]:
    """单次读取核心指数池本地 Parquet，同时计算市场广度与龙头 RS 掉头。"""
    syms = _core_index_symbols()
    if len(syms) < 10:
        err = {'available': False, 'error': '核心指数池成员不足'}
        return err, err
    ds = DataStore()
    start = (date.today() - timedelta(days=160)).strftime('%Y-%m-%d')
    data_map = ds.get(syms, start=start, auto_update=False, allow_stale=True)
    try:
        spy = ds.get(['SPY'], start=start, auto_update=auto_update_spy, allow_stale=not auto_update_spy).get('SPY')
    except Exception:
        spy = None
    return _breadth_from_map(syms, data_map), _leadership_from_map(syms, data_map, spy)


def _breadth() -> dict:
    b, _ = _breadth_and_leadership(auto_update_spy=False)
    return b


def _leadership_rs(auto_update_spy: bool = False) -> dict:
    _, l = _breadth_and_leadership(auto_update_spy=auto_update_spy)
    return l


# ── 合成温度 ────────────────────────────────────────────────
def _compose_thermometer(signals: dict, updated_at: str) -> dict:
    avail = [
        signal for key, signal in signals.items()
        if signal.get('available')
        and not (key == 'correlation' and signal.get('source') not in ('paper', 'ib'))
    ]
    total = sum(s.get('score', 0) for s in avail)
    max_total = (len(avail) * 2) or 1          # 每信号 0-2，随启用数量动态变化
    ratio = total / max_total

    if ratio >= 0.5:
        level, color, advice = 'high', 'red', '多信号共振 → 暂停新增波段仓，复核核心持仓 thesis 与失效条件'
    elif ratio >= 0.25:
        level, color, advice = 'mid', 'yellow', '风险信号升温 → 控制新增仓位，按半自动出场纪律观察'
    else:
        level, color, advice = 'low', 'green', '风险信号未触发 → 维持既定仓位与半自动出场纪律'

    return {
        'level': level, 'color': color, 'score': total, 'max_score': max_total,
        'advice': advice,
        **signals,
        'updated_at': updated_at,
    }


def _with_live_correlation(cached: dict) -> dict:
    """市场维度信号走磁盘缓存，模拟盘持仓相关性每次实时读取本地账本（<10ms）。"""
    signals = {
        'vix_term':    cached.get('vix_term') or {'available': False},
        'correlation': _portfolio_correlation(),
        'breadth':     cached.get('breadth') or {'available': False},
        'leadership':  cached.get('leadership') or {'available': False},
    }
    return _compose_thermometer(signals, str(cached.get('updated_at') or ''))


def get_thermometer(force: bool = False) -> dict:
    """返回风险温度计。

    - force=False（页面打开）：优先读取磁盘/内存缓存并实时叠加模拟盘相关性（秒开、零外网请求）；
      首次无磁盘缓存时纯本地计算一次并落盘。
    - force=True（手动「全部刷新」或定时任务 `risk_snapshot`）：联网更新 VIX/VIX3M/SPY 并重算落盘。
    """
    global _MEM_THERMO
    cur_mtime = _disk_mtime()

    if not force:
        if _MEM_THERMO and _MEM_THERMO[0] == cur_mtime and cur_mtime > 0:
            return _with_live_correlation(_MEM_THERMO[1])
        disk = _read_disk_cache()
        if disk:
            _MEM_THERMO = (cur_mtime, disk)
            return _with_live_correlation(disk)

    with _LOCK:
        breadth, leadership = _breadth_and_leadership(auto_update_spy=force)
        signals = {
            'vix_term':    _vix_term_structure(auto_update=force),
            'correlation': _portfolio_correlation(),
            'breadth':     breadth,
            'leadership':  leadership,
        }
        payload = _compose_thermometer(signals, time.strftime('%Y-%m-%d %H:%M:%S'))
        _write_disk_cache(payload)
        _MEM_THERMO = (_disk_mtime(), payload)
        return payload


def _pillar(score: float | None, level: str | None, label: str,
            available: bool = True, detail: str = '') -> dict:
    return {
        'label': label,
        'available': available,
        'score': round(float(score), 1) if score is not None else None,
        'level': level if available else 'unknown',
        'detail': detail,
    }


def _parse_fear_greed_payload(payload: dict) -> dict:
    """解析 CNN Fear & Greed Index 官方 JSON（含历史对照与近 90 日曲线）。"""
    fg = payload.get('fear_and_greed') if isinstance(payload, dict) else None
    if not isinstance(fg, dict):
        raise ValueError('CNN 指数数据格式异常')
    score = fg.get('score')
    rating = str(fg.get('rating') or '').strip().lower()
    ts = fg.get('timestamp')
    if (
        not isinstance(score, (int, float))
        or not np.isfinite(float(score))
        or float(score) < 0
        or float(score) > 100
        or rating not in _FEAR_GREED_LABELS
        or not isinstance(ts, str)
        or not ts
    ):
        raise ValueError('CNN 指数数据字段无效')

    def _opt_num(val) -> float | None:
        if isinstance(val, (int, float)) and np.isfinite(float(val)):
            return round(float(val), 1)
        return None

    def _rating_for(val: float | None) -> str | None:
        if val is None:
            return None
        if val < 25:
            return 'extreme fear'
        if val < 45:
            return 'fear'
        if val <= 55:
            return 'neutral'
        if val <= 75:
            return 'greed'
        return 'extreme greed'

    hist_raw = (payload.get('fear_and_greed_historical') or {}).get('data') or []
    history: list[dict] = []
    seen_dates: dict[str, dict] = {}
    for pt in hist_raw:
        if not isinstance(pt, dict):
            continue
        x_ms = pt.get('x')
        y_val = pt.get('y')
        if not isinstance(x_ms, (int, float)) or not isinstance(y_val, (int, float)):
            continue
        if not (np.isfinite(float(x_ms)) and np.isfinite(float(y_val))):
            continue
        d_str = datetime.fromtimestamp(float(x_ms) / 1000.0, tz=timezone.utc).strftime('%Y-%m-%d')
        pt_rating = str(pt.get('rating') or _rating_for(float(y_val)) or 'neutral').lower()
        seen_dates[d_str] = {
            'date': d_str,
            'score': round(float(y_val), 1),
            'rating': pt_rating,
            'label': _FEAR_GREED_LABELS.get(pt_rating, pt_rating),
        }
    if seen_dates:
        history = [seen_dates[k] for k in sorted(seen_dates.keys())[-90:]]

    prev_close = _opt_num(fg.get('previous_close'))
    prev_1w = _opt_num(fg.get('previous_1_week'))
    prev_1m = _opt_num(fg.get('previous_1_month'))
    prev_1y = _opt_num(fg.get('previous_1_year'))

    return {
        'available': True,
        'score': round(float(score), 1),
        'rating': rating,
        'label': _FEAR_GREED_LABELS[rating],
        'timestamp': ts,
        'previous_close': prev_close,
        'previous_close_label': _FEAR_GREED_LABELS.get(_rating_for(prev_close) or '', ''),
        'previous_1_week': prev_1w,
        'previous_1_week_label': _FEAR_GREED_LABELS.get(_rating_for(prev_1w) or '', ''),
        'previous_1_month': prev_1m,
        'previous_1_month_label': _FEAR_GREED_LABELS.get(_rating_for(prev_1m) or '', ''),
        'previous_1_year': prev_1y,
        'previous_1_year_label': _FEAR_GREED_LABELS.get(_rating_for(prev_1y) or '', ''),
        'history': history,
        'source': 'CNN',
        'source_url': 'https://www.cnn.com/markets/fear-and-greed',
        'is_stale': False,
        'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def _fg_disk_mtime() -> float:
    try:
        return _FEAR_GREED_CACHE_FILE.stat().st_mtime if _FEAR_GREED_CACHE_FILE.exists() else 0.0
    except Exception:
        return 0.0


def _read_fg_cache() -> dict | None:
    try:
        raw = json.loads(_FEAR_GREED_CACHE_FILE.read_text(encoding='utf-8'))
        if isinstance(raw, dict) and raw.get('available'):
            return raw
    except Exception:
        pass
    return None


def _write_fg_cache(payload: dict) -> None:
    try:
        _FEAR_GREED_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FEAR_GREED_CACHE_FILE.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(_FEAR_GREED_CACHE_FILE)
    except Exception:
        pass


def get_fear_greed(force: bool = False) -> dict:
    """获取 CNN 美股 Fear & Greed Index。

    - force=False（页面打开）：严格只读本地磁盘/内存缓存秒开，绝不阻塞联网；
    - force=True（手动刷新或 `risk_snapshot` 定时任务）：联网拉取 CNN 官方数据并落盘。
    """
    global _MEM_FEAR_GREED
    cur_mtime = _fg_disk_mtime()

    if not force:
        if _MEM_FEAR_GREED and _MEM_FEAR_GREED[0] == cur_mtime and cur_mtime > 0:
            return _MEM_FEAR_GREED[1]
        disk = _read_fg_cache()
        if disk:
            _MEM_FEAR_GREED = (cur_mtime, disk)
            return disk
        return {
            'available': False,
            'error': '尚未获取情绪快照，请前往「任务调度」运行「风险快照预热」',
            'source': 'CNN',
            'source_url': 'https://www.cnn.com/markets/fear-and-greed',
        }

    disk = _read_fg_cache()
    with _FG_LOCK:
        try:
            import requests

            resp = requests.get(
                _CNN_FEAR_GREED_URL,
                headers={
                    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
                    'Origin': 'https://www.cnn.com',
                    'Referer': 'https://www.cnn.com/markets/fear-and-greed',
                    'Accept': 'application/json',
                },
                timeout=10,
            )
            resp.raise_for_status()
            parsed = _parse_fear_greed_payload(resp.json())
            _write_fg_cache(parsed)
            _MEM_FEAR_GREED = (_fg_disk_mtime(), parsed)
            return parsed
        except Exception as exc:
            if disk:
                fallback = dict(disk)
                fallback['is_stale'] = True
                fallback['stale_reason'] = f'本次刷新失败：{exc}'
                _MEM_FEAR_GREED = (_fg_disk_mtime(), fallback)
                return fallback
            return {
                'available': False,
                'error': f'CNN 数据暂不可用：{exc}',
                'source': 'CNN',
                'source_url': 'https://www.cnn.com/markets/fear-and-greed',
            }


def get_dashboard(force: bool = False) -> dict:
    """统一风险驾驶舱。

    Market / Portfolio / Leverage 保持独立口径，综合灯号只做共振提示，
    不直接连接自动交易或修改仓位参数。
    """
    from web.services import leverage_monitor_svc

    thermometer = get_thermometer(force=force)
    leverage = leverage_monitor_svc.get_dashboard(force=force)
    fear_greed = get_fear_greed(force=force)

    market_parts = [
        thermometer.get('vix_term') or {},
        thermometer.get('breadth') or {},
        thermometer.get('leadership') or {},
    ]
    market_available = [part for part in market_parts if part.get('available')]
    market_points = sum(float(part.get('score') or 0) for part in market_available)
    market_max = len(market_available) * 2
    market_score = round(market_points / market_max * 100, 1) if market_max else None
    market_level = (
        'high' if market_score is not None and market_score >= 50
        else 'mid' if market_score is not None and market_score >= 25
        else 'low'
    )

    corr = thermometer.get('correlation') or {}
    portfolio_available = bool(corr.get('available')) and corr.get('source') in ('paper', 'ib')
    portfolio_score = float(corr.get('score') or 0) * 50 if portfolio_available else None
    portfolio_level = (
        'high' if portfolio_score is not None and portfolio_score >= 100
        else 'mid' if portfolio_score is not None and portfolio_score >= 50
        else 'low'
    )

    lev_summary = leverage.get('summary') or {}
    leverage_score = lev_summary.get('unwind_score')
    leverage_available = leverage_score is not None
    leverage_level = lev_summary.get('unwind_level', 'low')

    pillars = {
        'market': _pillar(
            market_score, market_level, '市场环境',
            available=bool(market_available),
            detail=' · '.join(
                str(part.get('label')) for part in market_available if part.get('label')
            ),
        ),
        'portfolio': _pillar(
            portfolio_score, portfolio_level, '组合结构',
            available=portfolio_available,
            detail=(
                f"平均相关 {corr.get('avg_corr')} · 有效持仓 {corr.get('enb_corr')}/{corr.get('n')}"
                if portfolio_available
                else str(corr.get('error') or '模拟盘暂无持仓')
            ),
        ),
        'leverage': _pillar(
            leverage_score, leverage_level, '杠杆压力',
            available=leverage_available,
            detail=(
                f"美股 · {lev_summary.get('state_label') or lev_summary.get('dominant_market') or 'US'}"
                if leverage_available else '杠杆行情不可用'
            ),
        ),
    }

    available_levels = [
        item['level'] for item in pillars.values() if item['available']
    ]
    high_count = available_levels.count('high')
    mid_count = available_levels.count('mid')
    if high_count or mid_count >= 2:
        overall_level = 'high'
    elif mid_count:
        overall_level = 'mid'
    else:
        overall_level = 'low'

    reasons: list[str] = []
    for key, item in pillars.items():
        if item['available'] and item['level'] != 'low':
            reasons.append(f"{item['label']}：{item['detail']}")
    if not reasons:
        reasons.append('当前可用指标尚未形成明显风险共振')

    market_high = pillars['market']['level'] == 'high'
    portfolio_high = pillars['portfolio']['level'] == 'high'
    leverage_high = pillars['leverage']['level'] == 'high'
    if market_high or leverage_high:
        core_advice = '复核核心持仓 thesis 与失效条件；不因单一技术信号机械清仓'
    else:
        core_advice = '核心中长期仓维持既定 thesis 与半自动出场纪律'
    if market_high:
        tactical_advice = '暂停追高和新增短线仓，优先压缩弱势、高 beta 波段仓'
    elif portfolio_high:
        tactical_advice = '暂停新增同主题仓位，避免继续放大相关性暴露'
    else:
        tactical_advice = '短线仓按既有仓位上限执行，继续观察风险是否共振'
    if leverage_high:
        leveraged_advice = '优先降低 2X/3X、margin 与高 beta 隔夜暴露'
    elif pillars['leverage']['level'] == 'mid':
        leveraged_advice = '停止增加杠杆，关注 inverse ETF 放量与 tracking dislocation'
    else:
        leveraged_advice = '未见明显 forced deleveraging；仍遵守既定杠杆上限'

    return {
        'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'overall': {
            'level': overall_level,
            'label': {'low': '低风险', 'mid': '警惕', 'high': '高风险'}[overall_level],
            'method': '任一维度高风险，或至少两个维度同时警惕，则升级为高风险',
        },
        'pillars': pillars,
        'reasons': reasons,
        'advice': {
            'core': core_advice,
            'tactical': tactical_advice,
            'leveraged': leveraged_advice,
        },
        'data_quality': {
            'thermometer_updated_at': thermometer.get('updated_at'),
            'leverage_generated_at': leverage.get('generated_at'),
            'leverage_is_stale': bool(leverage.get('is_stale')),
            'market_data_quality': leverage.get('market_data_quality'),
            'portfolio_source': corr.get('source', 'none'),
        },
        'thermometer': thermometer,
        'leverage': leverage,
        'fear_greed': fear_greed,
        'automated_action': False,
        'methodology_version': '1.0',
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='风险监控快照预热（风险温度计 + 美股杠杆压力 + Fear & Greed）')
    parser.add_argument('--refresh', action='store_true', default=True,
                        help='强制联网刷新并落盘风险温度计、美股杠杆压力与市场情绪缓存')
    parser.add_argument('--refresh-finra', action='store_true',
                        help='同时强制重新下载 FINRA 月度融资余额（默认 7 天内复用本地缓存）')
    args = parser.parse_args(argv)

    from web.services import leverage_monitor_svc

    t0 = time.monotonic()
    print('[风险快照预热] 开始刷新风险温度计（VIX/VIX3M/SPY + 市场广度 + 龙头RS + 模拟盘相关性）...', flush=True)
    thermo = get_thermometer(force=True)
    t1 = time.monotonic()
    print(
        f'  温度计完成：等级={thermo.get("level")} ({thermo.get("score")}/{thermo.get("max_score")}) · '
        f'耗时 {t1 - t0:.1f}s',
        flush=True,
    )

    print('[风险快照预热] 开始刷新 CNN Fear & Greed Index（美股市场情绪）...', flush=True)
    fg = get_fear_greed(force=True)
    t_fg = time.monotonic()
    if fg.get('available'):
        print(
            f'  市场情绪完成：{fg.get("score")}/100 ({fg.get("label")}) · 耗时 {t_fg - t1:.1f}s',
            flush=True,
        )
    else:
        print(f'  市场情绪获取失败：{fg.get("error")} · 耗时 {t_fg - t1:.1f}s', flush=True)

    print('[风险快照预热] 开始刷新美股杠杆压力（35只杠杆/基准ETF + FINRA融资余额）...', flush=True)
    lev = leverage_monitor_svc.get_dashboard(force=True, force_finra=bool(args.refresh_finra))
    t2 = time.monotonic()
    avail_cnt = sum(1 for p in (lev.get('products') or []) if p.get('available'))
    total_cnt = len(lev.get('products') or [])
    state_label = (lev.get('summary') or {}).get('state_label') or '—'
    print(
        f'  杠杆压力完成：状态={state_label} · 可用产品={avail_cnt}/{total_cnt} · '
        f'stale={bool(lev.get("is_stale"))} · 耗时 {t2 - t_fg:.1f}s',
        flush=True,
    )
    print(f'[风险快照预热] 全部完成，总耗时 {t2 - t0:.1f}s', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
