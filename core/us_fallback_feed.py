"""美股日线免 Key 备用数据源：东方财富（一级）+ 腾讯财经（二级）。

设计原则：
- 显式禁用系统代理（Session.trust_env = False），直连国内行情域名，
  避免走本地海外代理触发 ProxyError，也不影响 yfinance 的代理链路。
- 持久化已探测成功的市场代码映射（data/.us_fallback_secids.json），
  避免每次补齐重复试探 105/106/107 或 .OQ/.N/.AM。
- 自动跳过 '^' 开头的指数符号（如 ^VIX / ^VIX3M），交由 IBKR 或 Yahoo 处理。
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

_logger = logging.getLogger(__name__)

_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
    ),
    'Accept': 'application/json, text/plain, */*',
}

_EM_KLINE_URL = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
_TX_KLINE_URL = 'https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get'

# 东财美股市场前缀：105=NASDAQ, 106=NYSE, 107=AMEX/ETF
_EM_MARKETS = ('105', '106', '107')
# 腾讯美股后缀：.OQ=NASDAQ, .N=NYSE, .AM=AMEX/ETF
_TX_SUFFIXES = ('.OQ', '.N', '.AM')


class USFallbackFeed:
    """美股日线前复权备用源客户端（东方财富 + 腾讯财经，线程安全）。"""

    def __init__(
        self,
        cache_path: str | Path = Path('data') / '.us_fallback_secids.json',
        timeout: float = 8.0,
    ):
        self.cache_path = Path(cache_path)
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._local = threading.local()
        self._cache: dict[str, dict[str, str]] = self._load_cache()
        self._dirty = False

    def _session(self) -> requests.Session:
        sess = getattr(self._local, 'session', None)
        if sess is None:
            sess = requests.Session()
            # 强制直连国内行情域名，忽略 HTTP_PROXY / HTTPS_PROXY 环境变量
            sess.trust_env = False
            sess.headers.update(_HEADERS)
            self._local.session = sess
        return sess

    def _load_cache(self) -> dict[str, dict[str, str]]:
        default = {'eastmoney': {}, 'tencent': {}}
        if not self.cache_path.exists():
            return default
        try:
            raw = json.loads(self.cache_path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                return {
                    'eastmoney': dict(raw.get('eastmoney') or {}),
                    'tencent': dict(raw.get('tencent') or {}),
                }
        except Exception:
            pass
        return default

    def flush_cache(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(
                    json.dumps(self._cache, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding='utf-8',
                )
                self._dirty = False
            except Exception as exc:
                _logger.debug('[USFallbackFeed] 保存市场映射缓存失败：%s', exc)

    def _get_cached_id(self, provider: str, symbol: str) -> str | None:
        with self._lock:
            return self._cache.get(provider, {}).get(symbol.upper())

    def _set_cached_id(self, provider: str, symbol: str, mapped_id: str) -> None:
        with self._lock:
            bucket = self._cache.setdefault(provider, {})
            key = symbol.upper()
            if bucket.get(key) != mapped_id:
                bucket[key] = mapped_id
                self._dirty = True

    @staticmethod
    def _is_unsupported_symbol(symbol: str) -> bool:
        return not symbol or symbol.startswith('^')

    @staticmethod
    def _em_candidates(symbol: str, cached: str | None) -> list[str]:
        sym = symbol.upper().strip()
        # 东财美股双类别股用下划线：BF-B -> BF_B, BRK-B -> BRK_B
        em_sym = sym.replace('-', '_')
        cands = [f'{m}.{em_sym}' for m in _EM_MARKETS]
        if cached and cached in cands:
            cands.remove(cached)
            cands.insert(0, cached)
        elif cached:
            cands.insert(0, cached)
        return cands

    @staticmethod
    def _tx_candidates(symbol: str, cached: str | None) -> list[str]:
        sym = symbol.upper().strip()
        # 腾讯美股优先原代码，若含连字符则额外尝试点号与去连字符形式
        variants = [sym]
        if '-' in sym:
            variants.extend([sym.replace('-', '.'), sym.replace('-', '')])
        cands = [f'us{v}{sfx}' for v in variants for sfx in _TX_SUFFIXES]
        if cached and cached in cands:
            cands.remove(cached)
            cands.insert(0, cached)
        elif cached:
            cands.insert(0, cached)
        return cands

    @staticmethod
    def _clip_range(df: pd.DataFrame, start: str, end: str) -> pd.DataFrame | None:
        if df.empty:
            return None
        df = df[~df.index.duplicated(keep='last')].sort_index()
        df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
        df = df[['open', 'high', 'low', 'close', 'volume']].dropna()
        return df if not df.empty else None

    def fetch_eastmoney(self, symbol: str, start: str, end: str) -> pd.DataFrame | None:
        """从东方财富获取美股前复权日线（fqt=1）。"""
        if self._is_unsupported_symbol(symbol):
            return None
        beg = start.replace('-', '')
        end_str = end.replace('-', '')
        cached = self._get_cached_id('eastmoney', symbol)
        sess = self._session()

        for secid in self._em_candidates(symbol, cached):
            params = {
                'secid': secid,
                'fields1': 'f1,f2,f3,f4,f5,f6',
                'fields2': 'f51,f52,f53,f54,f55,f56',
                'klt': '101',
                'fqt': '1',
                'beg': beg,
                'end': end_str,
            }
            try:
                resp = sess.get(_EM_KLINE_URL, params=params, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception as exc:
                _logger.debug('[USFallbackFeed] 东财请求失败 %s (%s): %s', symbol, secid, exc)
                continue

            data = payload.get('data') if isinstance(payload, dict) else None
            klines = data.get('klines') if isinstance(data, dict) else None
            if not klines:
                continue

            rows = []
            for item in klines:
                parts = str(item).split(',')
                if len(parts) < 6:
                    continue
                try:
                    # 东财字段顺序：f51=日期, f52=开, f53=收, f54=高, f55=低, f56=成交量
                    rows.append({
                        'date': parts[0],
                        'open': float(parts[1]),
                        'close': float(parts[2]),
                        'high': float(parts[3]),
                        'low': float(parts[4]),
                        'volume': float(parts[5]),
                    })
                except (TypeError, ValueError):
                    continue
            if not rows:
                continue

            df = pd.DataFrame(rows)
            df['date'] = pd.to_datetime(df['date'])
            df = df.set_index('date')
            clipped = self._clip_range(df, start, end)
            if clipped is not None:
                self._set_cached_id('eastmoney', symbol, secid)
                return clipped
        return None

    def fetch_tencent(self, symbol: str, start: str, end: str) -> pd.DataFrame | None:
        """从腾讯财经获取美股前复权日线（qfqday）。"""
        if self._is_unsupported_symbol(symbol):
            return None
        try:
            start_d = date.fromisoformat(start)
            end_d = date.fromisoformat(end)
            # 腾讯接口按条数拉取，估算覆盖 start..today 所需交易日数并留足余量
            cal_days = max(15, (max(date.today(), end_d) - start_d).days + 15)
            n_bars = min(2000, max(30, int(cal_days * 0.78) + 20))
        except Exception:
            n_bars = 320

        cached = self._get_cached_id('tencent', symbol)
        sess = self._session()

        for tx_sym in self._tx_candidates(symbol, cached):
            params = {'param': f'{tx_sym},day,,,{n_bars},qfq'}
            try:
                resp = sess.get(_TX_KLINE_URL, params=params, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception as exc:
                _logger.debug('[USFallbackFeed] 腾讯请求失败 %s (%s): %s', symbol, tx_sym, exc)
                continue

            data_map = payload.get('data') if isinstance(payload, dict) else None
            entry = data_map.get(tx_sym) if isinstance(data_map, dict) else None
            if not isinstance(entry, dict):
                continue
            bars = entry.get('qfqday') or entry.get('day') or []
            if not bars:
                continue

            rows = []
            for item in bars:
                if not isinstance(item, list) or len(item) < 6:
                    continue
                try:
                    # 腾讯字段顺序：[日期, 开, 收, 高, 低, 成交量]
                    rows.append({
                        'date': item[0],
                        'open': float(item[1]),
                        'close': float(item[2]),
                        'high': float(item[3]),
                        'low': float(item[4]),
                        'volume': float(item[5]),
                    })
                except (TypeError, ValueError):
                    continue
            if not rows:
                continue

            df = pd.DataFrame(rows)
            df['date'] = pd.to_datetime(df['date'])
            df = df.set_index('date')
            clipped = self._clip_range(df, start, end)
            if clipped is not None:
                self._set_cached_id('tencent', symbol, tx_sym)
                return clipped
        return None

    def fetch(
        self,
        symbol: str,
        start: str,
        end: str,
        providers: tuple[str, ...] = ('eastmoney', 'tencent'),
    ) -> tuple[pd.DataFrame | None, str | None]:
        """按 providers 顺序尝试拉取，返回 (DataFrame, 命中源名)。"""
        if self._is_unsupported_symbol(symbol):
            return None, None
        for provider in providers:
            if provider == 'eastmoney':
                df = self.fetch_eastmoney(symbol, start, end)
            elif provider == 'tencent':
                df = self.fetch_tencent(symbol, start, end)
            else:
                continue
            if df is not None and not df.empty:
                return df, provider
        return None, None
