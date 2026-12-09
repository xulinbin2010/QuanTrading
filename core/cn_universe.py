"""A 股分板块成分股与名称映射管理。

严格拆池独立运行，绝不混板：
  - main（沪深主板）：沪深300 + 中证500 中的主板标的
  - chinext（创业板）：创业板指 + 中证500/中证1000 中的创业板标的
  - star（科创板）：科创50 + 科创100 标的
所有池均自动剔除 ST/*ST/退市警示股与北交所（8xx/920），并支持本地缓存与冷启动兜底。
"""
from __future__ import annotations

import json
import logging
import pickle
from datetime import datetime
from pathlib import Path

from core.cn_data_store import AStockDataStore, _ensure_cn_direct
from core.cn_market import (
    CN_BOARDS,
    classify_cn_board,
    get_board_config,
    is_cn_tradable_code,
    normalize_cn_code,
)

_ensure_cn_direct()
import akshare as ak  # noqa: E402

_logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[1]
_UNIVERSE_CACHE_DIR = _ROOT / 'data' / 'universe_cache'
_NAMES_CACHE_PATH = _ROOT / 'data' / '.astock_names_cache.pkl'

_BOARD_INDEX_SOURCES: dict[str, list[str]] = {
    'main': ['000300', '000905'],
    'chinext': ['399006', '000905', '000852'],
    'star': ['000688', '000698'],
}

_SOURCE_META: dict[str, dict] = {}


def _load_names_cache() -> dict[str, str]:
    if not _NAMES_CACHE_PATH.exists():
        return {}
    try:
        raw = pickle.loads(_NAMES_CACHE_PATH.read_bytes())
        if isinstance(raw, dict) and isinstance(raw.get('data'), dict):
            return {normalize_cn_code(k): str(v).strip() for k, v in raw['data'].items()}
        if isinstance(raw, dict):
            return {normalize_cn_code(k): str(v).strip() for k, v in raw.items()}
    except Exception:
        pass
    return {}


def _save_names_cache(name_map: dict[str, str]) -> None:
    try:
        _NAMES_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {'_time': datetime.now(), 'data': name_map}
        _NAMES_CACHE_PATH.write_bytes(pickle.dumps(payload))
    except Exception:
        pass


def get_cn_names(codes: list[str] | None = None, local_only: bool = True) -> dict[str, str]:
    """获取 A 股代码 → 中文名称映射（优先读 data/.astock_names_cache.pkl）。"""
    cache = _load_names_cache()
    if not local_only:
        missing = [normalize_cn_code(c) for c in (codes or []) if normalize_cn_code(c) not in cache]
        if not cache or missing:
            try:
                df = ak.stock_info_a_code_name()
                if df is not None and not df.empty:
                    code_col = 'code' if 'code' in df.columns else df.columns[0]
                    name_col = 'name' if 'name' in df.columns else df.columns[1]
                    for _, row in df.iterrows():
                        c = normalize_cn_code(str(row[code_col]))
                        n = str(row[name_col]).strip()
                        if c and n:
                            cache[c] = n
                    _save_names_cache(cache)
            except Exception as e:
                _logger.warning(f'[CNUniverse] 刷新股票名称表失败: {e}')

    if codes is None:
        return cache
    return {normalize_cn_code(c): cache.get(normalize_cn_code(c), normalize_cn_code(c)) for c in codes}


def _fetch_csindex_members(index_code: str) -> list[str]:
    """通过 akshare 拉取中证/深证指数成分代码列表。"""
    for fn_name in ('index_stock_cons_csindex', 'index_stock_cons'):
        fn = getattr(ak, fn_name, None)
        if fn is None:
            continue
        try:
            df = fn(symbol=index_code)
            if df is None or df.empty:
                continue
            for col in ('成分券代码', '品种代码', '股票代码', 'code', 'symbol'):
                if col in df.columns:
                    codes = [normalize_cn_code(v) for v in df[col].tolist()]
                    codes = [c for c in codes if c.isdigit() and len(c) == 6]
                    if codes:
                        return codes
        except Exception as e:
            _logger.debug(f'[CNUniverse] {fn_name}({index_code}) 失败: {e}')
    return []


def _cache_path(board: str) -> Path:
    return _UNIVERSE_CACHE_DIR / f'cn_{board}.json'


def _save_board_cache(board: str, tickers: list[str], source: str) -> None:
    now = datetime.now().astimezone().isoformat(timespec='seconds')
    _SOURCE_META[board] = {'source': source, 'as_of': now, 'count': len(tickers), 'cached': False}
    try:
        _UNIVERSE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(board).write_text(
            json.dumps({'asof': now, 'source': source, 'tickers': tickers}, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
    except Exception:
        pass


def _load_board_cache(board: str) -> list[str]:
    fp = _cache_path(board)
    if not fp.exists():
        return []
    try:
        data = json.loads(fp.read_text(encoding='utf-8'))
        raw = data.get('tickers') or []
        names = get_cn_names(local_only=True)
        cleaned = [
            normalize_cn_code(c) for c in raw
            if classify_cn_board(c) == board and is_cn_tradable_code(c, names.get(normalize_cn_code(c)))
        ]
        cleaned = list(dict.fromkeys(cleaned))
        if cleaned:
            _SOURCE_META[board] = {
                'source': data.get('source', 'cache'),
                'as_of': data.get('asof'),
                'count': len(cleaned),
                'cached': True,
            }
        return cleaned
    except Exception:
        return []


def _fallback_local_parquet_tickers(board: str) -> list[str]:
    """冷启动兜底：从 data/stocks_a/ 中扫描属于指定板块的已有 Parquet 代码。"""
    names = get_cn_names(local_only=True)
    store = AStockDataStore()
    matched: list[str] = []
    for code in store.list_local_codes():
        norm = normalize_cn_code(code)
        if classify_cn_board(norm) == board and is_cn_tradable_code(norm, names.get(norm)):
            matched.append(norm)
    matched = sorted(set(matched))
    if matched:
        _SOURCE_META[board] = {
            'source': 'local_stocks_a_fallback',
            'as_of': None,
            'count': len(matched),
            'cached': True,
        }
    return matched


def get_cn_tickers(board: str = 'main', local_only: bool = False) -> list[str]:
    """获取指定 A 股板块的严格隔离股票池（自动剔除 ST/*ST、北交所与跨板块标的）。"""
    get_board_config(board)

    if local_only:
        cached = _load_board_cache(board)
        if cached:
            return cached
        return _fallback_local_parquet_tickers(board)

    names = get_cn_names(local_only=False)
    pool: list[str] = []
    seen: set[str] = set()
    for idx_code in _BOARD_INDEX_SOURCES[board]:
        for raw_c in _fetch_csindex_members(idx_code):
            c = normalize_cn_code(raw_c)
            if c in seen:
                continue
            if classify_cn_board(c) != board:
                continue
            if not is_cn_tradable_code(c, names.get(c)):
                continue
            seen.add(c)
            pool.append(c)

    if pool:
        _save_board_cache(board, pool, 'csindex')
        return pool

    cached = _load_board_cache(board)
    if cached:
        return cached
    return _fallback_local_parquet_tickers(board)


def get_cn_universe_meta(board: str) -> dict:
    get_board_config(board)
    return dict(_SOURCE_META.get(board, {}))


def list_all_boards_summary() -> list[dict]:
    return [
        {
            'key': cfg['key'],
            'name': cfg['name'],
            'short_name': cfg['short_name'],
            'benchmark': cfg['benchmark'],
            'benchmark_name': cfg['benchmark_name'],
            'limit_pct': cfg['limit_pct'],
            'min_buy_shares': cfg['min_buy_shares'],
            'buy_step': cfg['buy_step'],
            'description': cfg['description'],
            'defaults': dict(cfg['defaults']),
        }
        for cfg in CN_BOARDS.values()
    ]
