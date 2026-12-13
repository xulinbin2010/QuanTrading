"""A 股 Parquet 本地数据存储层（akshare 数据源，复用 data/stocks_a/）。

设计要点：
  1. 仅把国内数据域名追加到 no_proxy/NO_PROXY，避免影响美股 yfinance 走代理；
  2. sina 源（stock_zh_a_daily）内部用 py_mini_racer，非线程安全，使用 _sina_lock 串行化；
  3. 统一把 Parquet DatetimeIndex 标准化为无时区 Timestamp（防止 ms/ns 对齐异常）；
  4. 除权价格基准检查：新旧数据重叠处价差 > 0.5% 时触发全段重拉覆盖前复权；
  5. 严禁因单次网络失败删除本地已有 Parquet。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

os.environ.setdefault('TQDM_DISABLE', '1')

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from core.cn_market import CN_BOARDS, get_board_config, latest_cn_closed_trading_day, normalize_cn_code
from core.io_utils import atomic_write_json, atomic_write_parquet

warnings.filterwarnings('ignore')

_logger = logging.getLogger(__name__)
_sina_lock = threading.Lock()
_http_local = threading.local()

_CN_DIRECT_DOMAINS = [
    'eastmoney.com', 'push2.eastmoney.com', 'push2his.eastmoney.com',
    'datacenter-web.eastmoney.com', 'datacenter.eastmoney.com',
    'sinajs.cn', 'sina.com.cn', 'finance.sina.com.cn',
    'gtimg.cn', 'web.ifzq.gtimg.cn', 'qq.com', 'proxy.finance.qq.com',
    'csindex.com.cn', 'swhysc.com', 'swsresearch.com',
]


def _get_http_session() -> requests.Session:
    sess = getattr(_http_local, 'session', None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        sess.mount('https://', adapter)
        sess.mount('http://', adapter)
        sess.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
        })
        _http_local.session = sess
    return sess


def _ensure_cn_direct() -> None:
    """把国内数据域名追加到 no_proxy/NO_PROXY，不影响美股代理。"""
    for key in ('no_proxy', 'NO_PROXY'):
        existing = os.environ.get(key, '')
        parts = [p.strip() for p in existing.split(',') if p.strip()]
        changed = False
        for d in _CN_DIRECT_DOMAINS:
            if d not in parts:
                parts.append(d)
                changed = True
        if changed:
            os.environ[key] = ','.join(parts)


_ensure_cn_direct()

import akshare as ak  # noqa: E402

INDEX_SYMBOLS: dict[str, dict[str, str]] = {
    'HS300': {'sina': 'sh000300', 'em': '000300', 'name': '沪深300'},
    'CYB':   {'sina': 'sz399006', 'em': '399006', 'name': '创业板指'},
    'KC50':  {'sina': 'sh000688', 'em': '000688', 'name': '科创50'},
    'ZZ500': {'sina': 'sh000905', 'em': '000905', 'name': '中证500'},
    'SH':    {'sina': 'sh000001', 'em': '000001', 'name': '上证指数'},
}


def _tx_symbol(code: str) -> str:
    c = normalize_cn_code(code)
    if c.startswith(('6', '9')):
        return 'sh' + c
    if c.startswith(('0', '3')):
        return 'sz' + c
    return 'bj' + c


def standardize_ohlcv_df(df: pd.DataFrame) -> pd.DataFrame:
    """标准化 DataFrame 的列名与 DatetimeIndex 单位。"""
    if df is None or df.empty:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        out.index = pd.to_datetime(out.index, errors='coerce')
    if out.index.tz is not None:
        out.index = out.index.tz_localize(None)
    if hasattr(out.index, 'as_unit'):
        out.index = out.index.as_unit('ns')
    out = out[~out.index.isna()]
    out = out[~out.index.duplicated(keep='last')].sort_index()
    for col in ['open', 'high', 'low', 'close', 'volume']:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors='coerce')
    req = [c for c in ['open', 'high', 'low', 'close', 'volume'] if c in out.columns]
    if len(req) < 5:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = out.dropna(subset=['open', 'high', 'low', 'close', 'volume'])
    valid_px = (out['open'] > 0) & (out['high'] > 0) & (out['low'] > 0) & (out['close'] > 0) & (out['volume'] >= 0)
    return out[valid_px]


def _normalize_hist_em(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    col_map = {
        '日期': 'date', '开盘': 'open', '收盘': 'close',
        '最高': 'high', '最低': 'low', '成交量': 'volume',
    }
    if not set(col_map.keys()).issubset(df.columns):
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = df.rename(columns=col_map)[['date', 'open', 'high', 'low', 'close', 'volume']].copy()
    out['date'] = pd.to_datetime(out['date'], errors='coerce')
    out = out.set_index('date')
    return standardize_ohlcv_df(out)


def _normalize_hist_sina(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = df.copy()
    out.columns = [str(c).lower() for c in out.columns]
    if 'date' not in out.columns:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    keep = ['date', 'open', 'high', 'low', 'close', 'volume', 'outstanding_share']
    out = out[[c for c in keep if c in out.columns]].copy()
    out['date'] = pd.to_datetime(out['date'], errors='coerce')
    out = out.set_index('date')
    if 'outstanding_share' in out.columns:
        out = out.rename(columns={'outstanding_share': 'shares'})
        out['shares'] = pd.to_numeric(out['shares'], errors='coerce')
    return standardize_ohlcv_df(out)


def _parse_tx_fqkline_rows(rows: list, sym: str, is_index: bool = False) -> pd.DataFrame:
    """解析腾讯 fqkline JSON 行数据并统一成交量单位为股（与新浪前复权口径完全一致）。

    腾讯返回行格式：[date, open, close, high, low, volume, ...（分红日可能带第 7 个字典元素）]。
    成交量单位实测规则：
      - 科创板个股（sh688*）：已为股（×1）
      - 主板/创业板个股及全部指数（sh000*/sz399*）：为手（×100）
    """
    if not rows or not isinstance(rows, list):
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    cleaned = [r[:6] for r in rows if isinstance(r, (list, tuple)) and len(r) >= 6]
    if not cleaned:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = pd.DataFrame(cleaned, columns=['date', 'open', 'close', 'high', 'low', 'volume'])
    out['date'] = pd.to_datetime(out['date'], errors='coerce')
    out = out.set_index('date')
    for col in ['open', 'high', 'low', 'close', 'volume']:
        out[col] = pd.to_numeric(out[col], errors='coerce')
    sym_low = sym.lower()
    if is_index or not sym_low.startswith('sh688'):
        out['volume'] = out['volume'] * 100.0
    out = out[['open', 'high', 'low', 'close', 'volume']]
    return standardize_ohlcv_df(out)


def _normalize_hist_tx(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = df.copy()
    out.columns = [str(c).lower() for c in out.columns]
    if 'date' not in out.columns:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    if 'volume' not in out.columns and 'amount' in out.columns:
        out['volume'] = out['amount']
    keep = ['date', 'open', 'high', 'low', 'close', 'volume']
    if not set(keep).issubset(out.columns):
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
    out = out[keep].copy()
    out['date'] = pd.to_datetime(out['date'], errors='coerce')
    out = out.set_index('date')
    return standardize_ohlcv_df(out)


class AStockDataStore:
    """A 股本地 OHLCV 存储（前复权 qfq，Parquet）。"""

    def __init__(self, data_dir: str | Path = 'data'):
        self.root = Path(data_dir)
        self.stocks_dir = self.root / 'stocks_a'
        self.stocks_dir.mkdir(parents=True, exist_ok=True)
        self._no_data: set[str] = set()
        self._no_data_lock = threading.Lock()
        self._known_gaps_path = self.root / '.cn_known_gaps.json'
        self._known_gaps_lock = threading.Lock()
        self._known_gaps: dict[str, set[str]] | None = None

    def _load_known_gaps(self) -> dict[str, set[str]]:
        with self._known_gaps_lock:
            if self._known_gaps is not None:
                return self._known_gaps
            loaded: dict[str, set[str]] = {}
            if self._known_gaps_path.exists():
                try:
                    raw = json.loads(self._known_gaps_path.read_text(encoding='utf-8'))
                    if isinstance(raw, dict):
                        for k, vals in raw.items():
                            if isinstance(vals, list):
                                loaded[str(k)] = {str(d) for d in vals if d}
                except Exception:
                    loaded = {}
            self._known_gaps = loaded
            return self._known_gaps

    def _save_known_gaps(self) -> None:
        with self._known_gaps_lock:
            if self._known_gaps is None:
                return
            try:
                payload = {k: sorted(v) for k, v in sorted(self._known_gaps.items()) if v}
                atomic_write_json(self._known_gaps_path, payload, indent=2)
            except Exception as exc:
                _logger.warning('[CN] 写入已知停牌空洞缓存失败: %s', exc)

    def _record_verified_gaps(self, code: str, remaining_missing: set[date]) -> None:
        gaps = self._load_known_gaps()
        iso_set = {d.isoformat() for d in remaining_missing}
        with self._known_gaps_lock:
            prev = gaps.get(code, set())
            if iso_set == prev:
                return
            if iso_set:
                gaps[code] = iso_set
            else:
                gaps.pop(code, None)
        self._save_known_gaps()

    def _path(self, key: str) -> Path:
        return self.stocks_dir / f'{key}.parquet'

    def _load_local(self, key: str) -> pd.DataFrame | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            df = pd.read_parquet(p)
            norm = standardize_ohlcv_df(df)
            return norm if not norm.empty else None
        except Exception:
            return None

    def _save_local(self, key: str, df: pd.DataFrame) -> None:
        norm = standardize_ohlcv_df(df)
        if norm.empty:
            return
        self.stocks_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_parquet(self._path(key), norm)

    def peek_last_date(self, key: str) -> date | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            df = pd.read_parquet(p, columns=['close'])
            if df.empty:
                return None
            return pd.Timestamp(df.index[-1]).date()
        except Exception:
            return None

    def list_local_codes(self) -> list[str]:
        codes: list[str] = []
        for p in sorted(self.stocks_dir.glob('*.parquet')):
            stem = p.stem
            if not stem.startswith('_idx_'):
                codes.append(stem)
        return codes

    def _download_tx_recent(
        self,
        sym: str,
        n_bars: int = 60,
        *,
        is_index: bool = False,
        retries: int = 2,
    ) -> pd.DataFrame:
        """直连腾讯 fqkline 近期前复权接口（纯 JSON、线程安全、15:05 收盘后即含当日 K 线）。"""
        bars = max(10, min(640, int(n_bars)))
        url = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'
        params = {'param': f'{sym},day,,,{bars},qfq'}
        for attempt in range(retries):
            try:
                resp = _get_http_session().get(url, params=params, timeout=8)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                node = (payload.get('data') or {}).get(sym) if isinstance(payload, dict) else None
                if not isinstance(node, dict):
                    return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
                rows = node.get('qfqday') or node.get('day')
                df = _parse_tx_fqkline_rows(rows, sym, is_index=is_index)
                if not df.empty:
                    return df
            except Exception:
                time.sleep(0.25 * (attempt + 1))
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])

    def _download_stock(
        self,
        code: str,
        start: str,
        retries: int = 3,
        target_day: date | None = None,
    ) -> pd.DataFrame:
        start_ymd = start.replace('-', '')
        start_ts = pd.Timestamp(start)
        sym = _tx_symbol(code)
        try:
            days_span = (date.today() - date.fromisoformat(start)).days
        except Exception:
            days_span = 9999

        # 增量及近 1.3 年窗口优先走腾讯直连 fqkline：无 py_mini_racer 锁且 15:05 收盘后即时含当日 K 线
        if days_span <= 500:
            n_bars = min(640, max(35, int(max(days_span, 1) * 0.85) + 25))
            tx_df = self._download_tx_recent(sym, n_bars=n_bars, is_index=False)
            if not tx_df.empty:
                sub = tx_df[tx_df.index >= start_ts]
                if not sub.empty:
                    return sub

        base_df = pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
        for attempt in range(retries):
            try:
                with _sina_lock:
                    raw = ak.stock_zh_a_daily(symbol=sym, start_date=start_ymd, adjust='qfq')
                df = _normalize_hist_sina(raw)
                if not df.empty:
                    base_df = df
                    break
            except Exception:
                time.sleep(0.35 * (attempt + 1))
        if base_df.empty:
            try:
                raw = ak.stock_zh_a_hist(symbol=code, period='daily', start_date=start_ymd, adjust='qfq')
                df = _normalize_hist_em(raw)
                if not df.empty:
                    base_df = df
            except Exception:
                pass
        if base_df.empty:
            try:
                raw = ak.stock_zh_a_hist_tx(symbol=sym, adjust='qfq', start_date=start_ymd)
                df = _normalize_hist_tx(raw)
                if not df.empty:
                    base_df = df
            except Exception as e:
                _logger.warning(f'[CNDataStore] {code} 三源均失败: {e}')

        if not base_df.empty:
            # 若长历史源尚未结算当日（典型：新浪 15:05-18:00 滞后），自动用腾讯近期补齐尾部
            if target_day is not None and base_df.index[-1].date() < target_day:
                tail_tx = self._download_tx_recent(sym, n_bars=30, is_index=False)
                if not tail_tx.empty and tail_tx.index[-1].date() > base_df.index[-1].date():
                    merged, need_full = self._merge_qfq(base_df, tail_tx)
                    if not need_full:
                        base_df = merged
            return base_df

        # 最后兜底：至少拉回腾讯近 640 个交易日
        fallback_tx = self._download_tx_recent(sym, n_bars=640, is_index=False)
        if not fallback_tx.empty:
            return fallback_tx[fallback_tx.index >= start_ts]
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])

    def _download_index(
        self,
        index_key: str,
        start: str,
        retries: int = 2,
        target_day: date | None = None,
    ) -> pd.DataFrame:
        meta = INDEX_SYMBOLS.get(index_key)
        if not meta:
            return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
        start_ts = pd.Timestamp(start)
        try:
            days_span = (date.today() - date.fromisoformat(start)).days
        except Exception:
            days_span = 9999

        if days_span <= 500:
            n_bars = min(640, max(35, int(max(days_span, 1) * 0.85) + 25))
            tx_df = self._download_tx_recent(meta['sina'], n_bars=n_bars, is_index=True)
            if not tx_df.empty:
                sub = tx_df[tx_df.index >= start_ts]
                if not sub.empty:
                    return sub

        base_df = pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
        for attempt in range(retries):
            try:
                with _sina_lock:
                    raw = ak.stock_zh_index_daily(symbol=meta['sina'])
                if raw is not None and not raw.empty:
                    out = raw.copy()
                    out.columns = [str(c).lower() for c in out.columns]
                    if 'date' in out.columns:
                        out['date'] = pd.to_datetime(out['date'], errors='coerce')
                        out = out.set_index('date')
                    df = standardize_ohlcv_df(out)
                    if not df.empty:
                        base_df = df[df.index >= start_ts]
                        break
            except Exception:
                time.sleep(0.35 * (attempt + 1))
        if base_df.empty:
            try:
                raw = ak.index_zh_a_hist(
                    symbol=meta['em'],
                    period='daily',
                    start_date=start.replace('-', ''),
                    end_date=date.today().strftime('%Y%m%d'),
                )
                df = _normalize_hist_em(raw)
                if not df.empty:
                    base_df = df
            except Exception as e:
                _logger.warning(f'[CNDataStore] 指数 {index_key} 下载失败: {e}')

        if not base_df.empty:
            if target_day is not None and base_df.index[-1].date() < target_day:
                tail_tx = self._download_tx_recent(meta['sina'], n_bars=30, is_index=True)
                if not tail_tx.empty and tail_tx.index[-1].date() > base_df.index[-1].date():
                    merged = pd.concat([base_df, tail_tx])
                    base_df = standardize_ohlcv_df(merged[~merged.index.duplicated(keep='last')].sort_index())
            return base_df

        fallback_tx = self._download_tx_recent(meta['sina'], n_bars=640, is_index=True)
        if not fallback_tx.empty:
            return fallback_tx[fallback_tx.index >= start_ts]
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])

    @staticmethod
    def _merge_qfq(local: pd.DataFrame, fresh: pd.DataFrame) -> tuple[pd.DataFrame, bool]:
        """合并新旧前复权数据；若重叠日价差 > 0.5%，返回 (local, True) 表示需要全量重拉。"""
        overlap = local.index.intersection(fresh.index)
        if not overlap.empty:
            lc = local.loc[overlap, 'close'].astype(float)
            fc = fresh.loc[overlap, 'close'].astype(float)
            rel_diff = ((lc - fc).abs() / lc.replace(0, float('nan'))).max()
            if pd.notna(rel_diff) and float(rel_diff) > 0.005:
                return local, True
        merged = pd.concat([local, fresh])
        merged = merged[~merged.index.duplicated(keep='last')].sort_index()
        if 'shares' in merged.columns:
            merged['shares'] = merged['shares'].ffill()
        return standardize_ohlcv_df(merged), False

    @staticmethod
    def _cap_closed_day(end: str | None = None) -> date:
        """返回允许写入/请求的最大已收盘交易日（杜绝盘中写入未收盘 K 线）。"""
        closed = latest_cn_closed_trading_day()
        if end:
            try:
                return min(date.fromisoformat(end), closed)
            except Exception:
                return closed
        return closed

    @staticmethod
    def _clip_to_day(df: pd.DataFrame, max_day: date) -> pd.DataFrame:
        if df is None or df.empty:
            return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
        return df[df.index <= pd.Timestamp(max_day)]

    @staticmethod
    def _find_internal_gap_dates(
        local: pd.DataFrame | None,
        reference_dates: set[date] | None,
        lookback_days: int = 365,
        ignore_dates: set[str] | None = None,
    ) -> set[date]:
        """返回近一年存续期内相对于板块基准指数的缺失交易日集合（自动跳过已确认的历史停牌日）。"""
        if local is None or len(local) < 2 or not reference_dates:
            return set()
        local_dates = set(local.index.date)
        earliest_local = local.index[0].date()
        latest_local = local.index[-1].date()
        ref_max = max(reference_dates)
        win_start = max(earliest_local, ref_max - timedelta(days=lookback_days))
        expected = {d for d in reference_dates if win_start <= d <= latest_local}
        missing = expected - local_dates
        if ignore_dates:
            missing = {d for d in missing if d.isoformat() not in ignore_dates}
        return missing

    @classmethod
    def _find_internal_gap_start(
        cls,
        local: pd.DataFrame | None,
        reference_dates: set[date] | None,
        lookback_days: int = 365,
        ignore_dates: set[str] | None = None,
    ) -> date | None:
        """对照板块基准指数交易日历，检查近一年存续期内是否存在未确认的中间缺失交易日。"""
        missing = cls._find_internal_gap_dates(local, reference_dates, lookback_days, ignore_dates=ignore_dates)
        if not missing or local is None:
            return None
        earliest_local = local.index[0].date()
        return max(earliest_local, min(missing) - timedelta(days=5))

    def _update_one(
        self,
        code: str,
        start: str,
        *,
        target_day: date | None = None,
        reference_dates: set[date] | None = None,
        check_gaps: bool = False,
        backfill_history: bool = False,
    ) -> pd.DataFrame:
        local = self._load_local(code)
        req_start = date.fromisoformat(start) if isinstance(start, str) else start
        cap_day = target_day or self._cap_closed_day()

        if local is not None and not local.empty:
            earliest_local = local.index[0].date()
            latest_local = local.index[-1].date()

            if backfill_history and earliest_local > req_start + timedelta(days=10):
                full_df = self._clip_to_day(self._download_stock(code, start, target_day=cap_day), cap_day)
                if not full_df.empty:
                    self._save_local(code, full_df)
                    return full_df

            candidates: list[date] = []
            if latest_local < cap_day:
                candidates.append(latest_local - timedelta(days=5))
            checked_gap = False
            if check_gaps and reference_dates:
                known = self._load_known_gaps().get(code, set())
                gap_start = self._find_internal_gap_start(local, reference_dates, ignore_dates=known)
                if gap_start is not None:
                    candidates.append(gap_start)
                    checked_gap = True

            if not candidates:
                return local

            inc_start = min(candidates).strftime('%Y-%m-%d')
            fresh = self._clip_to_day(self._download_stock(code, inc_start, target_day=cap_day), cap_day)
            if fresh.empty:
                return local
            merged, need_full = self._merge_qfq(local, fresh)
            if need_full:
                full_start = min(req_start, earliest_local).strftime('%Y-%m-%d')
                full_df = self._clip_to_day(self._download_stock(code, full_start, target_day=cap_day), cap_day)
                if not full_df.empty:
                    self._save_local(code, full_df)
                    final_df = full_df
                else:
                    final_df = local
            else:
                self._save_local(code, merged)
                final_df = merged

            # 若本次已向源拉取验证过空洞，仍缺失的交易日说明个股当时停牌，记录之避免后续反复重拉
            if checked_gap and reference_dates:
                still_missing = self._find_internal_gap_dates(final_df, reference_dates)
                self._record_verified_gaps(code, still_missing)
            return final_df

        full_df = self._clip_to_day(self._download_stock(code, start, target_day=cap_day), cap_day)
        if not full_df.empty:
            self._save_local(code, full_df)
        else:
            with self._no_data_lock:
                self._no_data.add(code)
        return full_df

    def get(
        self,
        codes: list[str],
        start: str = '2023-01-01',
        end: str | None = None,
        min_rows: int = 40,
        auto_update: bool = False,
        max_workers: int = 6,
        reference_dates: set[date] | None = None,
        check_gaps: bool = False,
        backfill_history: bool = False,
    ) -> dict[str, pd.DataFrame]:
        """批量读取/可选增量更新 A 股前复权日线，返回 {code: DataFrame}。"""
        norm_codes = list(dict.fromkeys(normalize_cn_code(c) for c in codes if c))
        start_ts = pd.Timestamp(start)
        end_ts = pd.Timestamp(end) if end else None
        cap_day = self._cap_closed_day(end)

        result: dict[str, pd.DataFrame] = {}
        if auto_update:
            with self._no_data_lock:
                skip_no_data = set(self._no_data)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(
                        self._update_one,
                        c,
                        start,
                        target_day=cap_day,
                        reference_dates=reference_dates,
                        check_gaps=check_gaps,
                        backfill_history=backfill_history,
                    ): c
                    for c in norm_codes
                    if c not in skip_no_data
                }
                for fut in as_completed(futs):
                    c = futs[fut]
                    try:
                        df = fut.result()
                        if df is not None and not df.empty:
                            result[c] = df
                    except Exception:
                        pass
        else:
            for c in norm_codes:
                df = self._load_local(c)
                if df is not None and not df.empty:
                    result[c] = df

        filtered: dict[str, pd.DataFrame] = {}
        for c, df in result.items():
            sub = df[df.index >= start_ts]
            if end_ts is not None:
                sub = sub[sub.index <= end_ts]
            if len(sub) >= min_rows:
                filtered[c] = sub
        return filtered

    def get_index(
        self,
        index_key: str,
        start: str = '2022-01-01',
        end: str | None = None,
        auto_update: bool = False,
    ) -> pd.DataFrame:
        """获取基准指数日线（如 'HS300' / 'CYB' / 'KC50'），本地文件为 _idx_{key}.parquet。"""
        key = f'_idx_{index_key}'
        local = self._load_local(key)
        start_ts = pd.Timestamp(start)
        end_ts = pd.Timestamp(end) if end else None
        cap_day = self._cap_closed_day(end)

        df = local
        if auto_update:
            earliest_local = df.index[0].date() if (df is not None and not df.empty) else None
            latest_local = df.index[-1].date() if (df is not None and not df.empty) else None
            req_start_d = start_ts.date()
            need_earlier = earliest_local is not None and earliest_local > req_start_d + timedelta(days=10)
            need_dl = df is None or df.empty or latest_local is None or latest_local < cap_day or need_earlier
            if need_dl:
                if df is None or df.empty:
                    dl_start = '2020-01-01'
                elif need_earlier:
                    dl_start = min(start, (latest_local - timedelta(days=5)).strftime('%Y-%m-%d'))
                else:
                    dl_start = (latest_local - timedelta(days=5)).strftime('%Y-%m-%d')
                fresh = self._clip_to_day(
                    self._download_index(index_key, start=dl_start, target_day=cap_day),
                    cap_day,
                )
                if not fresh.empty:
                    if df is not None and not df.empty:
                        merged = pd.concat([df, fresh])
                        df = standardize_ohlcv_df(merged[~merged.index.duplicated(keep='last')].sort_index())
                    else:
                        df = fresh
                    self._save_local(key, df)

        if df is None or df.empty:
            return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume'])
        sub = df[df.index >= start_ts]
        if end_ts is not None:
            sub = sub[sub.index <= end_ts]
        return sub


_CN_UNFILLABLE_FILE = Path(__file__).resolve().parents[1] / 'data' / '.cn_sync_unfillable.json'


def load_cn_unfillable_for_date(
    board: str,
    target_date: str | None,
    *,
    unfillable_file: Path | None = None,
) -> set[str]:
    fp = unfillable_file or _CN_UNFILLABLE_FILE
    if not target_date or not fp.exists():
        return set()
    try:
        raw = json.loads(fp.read_text(encoding='utf-8'))
        entry = raw.get(board) if isinstance(raw, dict) else None
        if not isinstance(entry, dict) or entry.get('target_date') != target_date:
            return set()
        return {str(s).strip() for s in (entry.get('symbols') or []) if s}
    except Exception:
        return set()


def save_cn_unfillable_for_date(
    board: str,
    target_date: str | None,
    symbols: set[str],
    *,
    unfillable_file: Path | None = None,
) -> None:
    if not target_date:
        return
    fp = unfillable_file or _CN_UNFILLABLE_FILE
    tmp_path: Path | None = None
    try:
        raw: dict = {}
        if fp.exists():
            try:
                loaded = json.loads(fp.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        raw[board] = {'target_date': target_date, 'symbols': sorted(symbols)}
        atomic_write_json(fp, raw, indent=2)
    except Exception:
        pass


def is_small_cn_unfillable_minority(remaining: int, total: int, up_to_date: int) -> bool:
    """仅当基准最新、绝大多数标的最新且残留极少数时（典型：当日停牌），记为当期无数据豁免。"""
    if remaining <= 0:
        return True
    if up_to_date <= 0:
        return False
    if total <= 10:
        return remaining < total
    return remaining <= 20 and (remaining / total) <= 0.10


def record_cn_unfillable_after_sync(
    board: str,
    store: AStockDataStore | None = None,
    *,
    unfillable_file: Path | None = None,
    tickers: list[str] | None = None,
    target_day: date | None = None,
) -> list[str]:
    """在一次完整补齐结束后，将基准已最新但仍无当日数据的极少数标的（如当日停牌）记为当期豁免。"""
    from core.cn_universe import get_cn_tickers

    bcfg = get_board_config(board)
    syms = list(tickers) if tickers is not None else get_cn_tickers(board, local_only=True)
    st = store or AStockDataStore()
    eff_day = target_day or latest_cn_closed_trading_day()
    target_str = eff_day.isoformat()
    bench_date = st.peek_last_date(f'_idx_{bcfg["benchmark"]}')
    bench_ok = bench_date is not None and (eff_day - bench_date).days <= 0
    if not bench_ok:
        return []

    up_to_date = 0
    still_actionable: set[str] = set()
    for code in syms:
        last_d = st.peek_last_date(code)
        if last_d is None:
            still_actionable.add(code)
            continue
        gap_days = (eff_day - last_d).days
        if gap_days <= 0:
            up_to_date += 1
        elif gap_days <= 30:
            still_actionable.add(code)

    if is_small_cn_unfillable_minority(len(still_actionable), len(syms), up_to_date):
        save_cn_unfillable_for_date(board, target_str, still_actionable, unfillable_file=unfillable_file)
        return sorted(still_actionable)
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='A 股历史行情增量补齐工具')
    parser.add_argument('--board', default='all', choices=['all', 'main', 'chinext', 'star'])
    parser.add_argument('--start', default='2022-01-01')
    parser.add_argument('--check-gaps', action='store_true',
                        help='对照板块基准指数交易日历检测并补齐中间缺失交易日空洞')
    parser.add_argument('--full-history', action='store_true',
                        help='同时检查并向前补齐早于本地首日的历史')
    parser.add_argument('--refresh-constituents', action='store_true',
                        help='先联网刷新板块成分股清单（默认优先用本地缓存，缺失时自动联网）')
    parser.add_argument('--include-stale', action='store_true',
                        help='强制连同本地落后超 30 天的标的也一起回补（默认仅在单板块大面积断档>15%%时自动回补）')
    args = parser.parse_args(argv)

    from core.cn_universe import get_cn_tickers

    t0 = time.monotonic()
    target_day = latest_cn_closed_trading_day()
    boards = list(CN_BOARDS.keys()) if args.board == 'all' else [args.board]
    store = AStockDataStore()

    print(
        f'\n[A股补齐] 板块={",".join(boards)} | 目标收盘日={target_day.isoformat()} | '
        f'空洞检测={"开启" if args.check_gaps else "关闭"}',
        flush=True,
    )

    for b in boards:
        bt0 = time.monotonic()
        cfg = CN_BOARDS[b]
        print(f'\n── {cfg["name"]}（基准 {cfg["benchmark_name"]}）──', flush=True)
        bench_df = store.get_index(cfg['benchmark'], start=args.start, auto_update=True)
        bench_dates = set(bench_df.index.date) if not bench_df.empty else None
        bench_latest = bench_df.index[-1].date().isoformat() if not bench_df.empty else '无'
        print(f'  基准 {cfg["benchmark_name"]} 截止：{bench_latest}', flush=True)

        tickers = get_cn_tickers(b, local_only=not args.refresh_constituents)

        # 预筛需要补齐的标的：本地缺失 / 尾部落后(30天内) / 未验证的新中间空洞 / 显式 full-history
        known_gaps = store._load_known_gaps() if args.check_gaps else {}
        need_codes: list[str] = []
        long_stale_codes: list[str] = []
        gap_codes = 0
        for code in tickers:
            last_d = store.peek_last_date(code)
            if last_d is None or args.full_history:
                need_codes.append(code)
                continue
            gap_days = (target_day - last_d).days
            if gap_days > 30:
                long_stale_codes.append(code)
                continue
            if last_d < target_day:
                need_codes.append(code)
                continue
            if args.check_gaps and bench_dates:
                local_df = store._load_local(code)
                if store._find_internal_gap_start(local_df, bench_dates, ignore_dates=known_gaps.get(code)) is not None:
                    need_codes.append(code)
                    gap_codes += 1

        # 若显式指定 --include-stale，或某板块超 15% 标的落后 >30 天（典型停服/大面积断档而非个别停牌），自动回补
        mass_stale = len(tickers) > 0 and (len(long_stale_codes) / len(tickers)) > 0.15
        if long_stale_codes and (args.include_stale or mass_stale):
            reason = '显式 --include-stale' if args.include_stale else f'落后超30天占比达 {len(long_stale_codes)}/{len(tickers)}（疑似大面积断档）'
            print(f'  [自动回补] {reason}，纳入 {len(long_stale_codes)} 只过期标的同步更新', flush=True)
            need_codes.extend(long_stale_codes)
            long_stale_skipped = 0
        else:
            long_stale_skipped = len(long_stale_codes)

        if not need_codes:
            stale_note = f'（跳过长期停牌/退市 {long_stale_skipped} 只）' if long_stale_skipped else ''
            print(f'  {cfg["name"]} 活跃标的已全部最新（截止 {target_day.isoformat()}）{stale_note}，跳过下载', flush=True)
        else:
            gap_note = f'（含新检出空洞 {gap_codes} 只）' if gap_codes else ''
            stale_note = f' · 跳过长期停牌 {long_stale_skipped} 只' if long_stale_skipped else ''
            print(f'  需补齐 {len(need_codes)}/{len(tickers)} 只{gap_note}{stale_note}，分批增量下载中...', flush=True)
            batch_size = 40
            total_batches = (len(need_codes) + batch_size - 1) // batch_size
            ok_total = 0
            for bi in range(total_batches):
                chunk = need_codes[bi * batch_size: (bi + 1) * batch_size]
                res = store.get(
                    chunk,
                    start=args.start,
                    min_rows=1,
                    auto_update=True,
                    max_workers=8,
                    reference_dates=bench_dates,
                    check_gaps=bool(args.check_gaps),
                    backfill_history=bool(args.full_history),
                )
                ok_total += len(res)
                done = min((bi + 1) * batch_size, len(need_codes))
                print(
                    f'    进度：批次 {bi + 1}/{total_batches} · {done}/{len(need_codes)} 只（有效 {ok_total}）',
                    flush=True,
                )
            print(
                f'  {cfg["name"]} 补齐完成：有效 {ok_total}/{len(need_codes)} 只，耗时 {round(time.monotonic() - bt0, 1)}s',
                flush=True,
            )

        # 登记当期停牌/无数据豁免（避免停牌个股导致界面永远显示「A股待补」），并清理磁盘扫描缓存
        try:
            unfillable = record_cn_unfillable_after_sync(b, store=store)
            if unfillable:
                print(f'  当期停牌/无数据保留旧档：{len(unfillable)} 只（{", ".join(unfillable[:8])}）', flush=True)
        except Exception:
            pass

        try:
            scan_cache = store.root.parent / f'.cn_scan_{b}.json'
            scan_cache.unlink(missing_ok=True)
        except Exception:
            pass

    print(f'\n[A股补齐全部完成] 总耗时 {round(time.monotonic() - t0, 1)}s', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
