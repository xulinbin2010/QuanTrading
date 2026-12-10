"""
Parquet-based 本地数据存储层（替代 MySQL + MarketCache）。

目录结构：
  data/
  └── stocks/
      ├── AAPL.parquet          ← 个股 OHLCV，index=date（DatetimeIndex）
      └── ...

用法：
  from core.data_store import DataStore
  store = DataStore()

  # 获取指定时间段的数据（自动增量更新）
  data = store.get(['AAPL', 'SPY'], start='2024-01-01', end='2024-12-31')
  # → {symbol: DataFrame(open/high/low/close/volume)}

  # 获取 date × symbol 收盘价矩阵（横截面分析）
  close = store.load_multi(['AAPL', 'SPY'], '2024-01-01', '2024-12-31')
  spy = close['SPY']

CLI（独立运行，下载 / 更新数据）：
  uv run python -m core.data_store --universe sp500 --start 2022-01-01
"""

import logging
import os
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd
import yfinance as yf

from core.market_calendar import (
    count_us_trading_days_between,
    get_us_market_status,
    last_closed_us_trading_day,
)

warnings.filterwarnings('ignore')

_logger = logging.getLogger(__name__)
# key: str(parquet_path) -> (st_mtime_ns, latest_date)
_PARQUET_LAST_DATE_MTIME_CACHE: dict[str, tuple[int, date | None]] = {}

# 关键宏观指数与行业 ETF（供定时补数与健康检查复用，不含杠杆 ETF）
KEY_ETF_SYMBOLS: tuple[str, ...] = (
    'SPY', 'QQQ', 'IWM', '^VIX',
    'XLB', 'XLC', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLRE', 'XLU', 'XLV', 'XLY',
)

_VALID_SOURCES: tuple[str, ...] = ('ibkr', 'eastmoney', 'tencent', 'yahoo')
_SOURCE_LABELS: dict[str, str] = {
    'ibkr': 'IBKR',
    'eastmoney': '东方财富',
    'tencent': '腾讯',
    'yahoo': 'Yahoo',
}


class DataStore:
    """
    Parquet-based 本地 OHLCV 数据存储。

    - stocks/{SYMBOL}.parquet  : 个股全历史，index=date（DatetimeIndex）

    核心方法：
      get(symbols, start, end)       → dict[str, DataFrame]   # 主入口，自动增量更新
      update(symbols, start, end)                              # 仅下载缺失部分
      load_multi(symbols, start, end) → DataFrame             # date×symbol 横截面矩阵
    """

    _VALID_SOURCES = _VALID_SOURCES
    _SOURCE_LABELS = _SOURCE_LABELS

    def __init__(
        self,
        data_dir: str | Path = 'data',
        ibkr_store=None,
        fallback_feed=None,
        source_order: tuple[str, ...] | list[str] | None = None,
        ibkr_interval: float = 0.15,
    ):
        self.root       = Path(data_dir)
        self.stocks_dir = self.root / 'stocks'
        self.stocks_dir.mkdir(parents=True, exist_ok=True)
        # update() 期间发现上游无数据（同批其他有数据）的 symbol，_load() 直接过滤
        self._no_data_syms: set[str] = set()
        # update()→_date_range() 期间缓存各 symbol 的最新日期，_load() 复用避免重复读文件
        self._last_date_cache: dict[str, 'date | None'] = {}
        # 可选：IBKRDataStore 实例（用于优先拉取或复权历史重建）
        self._ibkr_store = ibkr_store
        # 可选：USFallbackFeed 实例（东方财富 + 腾讯免代理直连）
        self._fallback_feed = fallback_feed
        if source_order is not None:
            cleaned = tuple(s for s in source_order if s in _VALID_SOURCES)
            self._source_order = cleaned or ('yahoo',)
        elif fallback_feed is not None:
            self._source_order = ('yahoo', 'eastmoney', 'tencent')
        else:
            self._source_order = ('yahoo',)
        self._ibkr_interval = max(0.0, float(ibkr_interval))
        self._yahoo_tripped = False
        self._last_source_counts: dict[str, int] = {}
        self._last_batch_saved_syms: set[str] = set()

    def _get_fallback_feed(self):
        if self._fallback_feed is None:
            from core.us_fallback_feed import USFallbackFeed
            self._fallback_feed = USFallbackFeed(cache_path=self.root / '.us_fallback_secids.json')
        return self._fallback_feed

    def _has_active_ibkr(self) -> bool:
        store = self._ibkr_store
        if store is None:
            return False
        is_conn = getattr(store, 'is_connected', None)
        connected = bool(is_conn()) if callable(is_conn) else bool(getattr(store, '_ib', None))
        return connected and not bool(getattr(store, 'pacing_tripped', False))

    def _split_in_range(self, sym: str, d1, d2) -> bool:
        """只在来源确认拆股或合股后，允许重新下载并验证整段历史。"""
        lo, hi = sorted([pd.Timestamp(d1).date(), pd.Timestamp(d2).date()])
        try:
            splits = yf.Ticker(sym).splits
        except Exception:
            return False
        if splits is None or len(splits) == 0:
            return False
        for ts, ratio in splits.items():
            if lo <= ts.date() <= hi and ratio and ratio != 1.0:
                return True
        return False

    def _dividend_in_range(self, sym: str, d1, d2) -> bool:
        """检查区间内是否有除息分红记录（分红调整会导致全历史前复权价微幅下调）。"""
        lo, hi = sorted([pd.Timestamp(d1).date(), pd.Timestamp(d2).date()])
        try:
            divs = yf.Ticker(sym).dividends
        except Exception:
            return False
        if not isinstance(divs, pd.Series) or len(divs) == 0:
            return False
        for ts, val in divs.items():
            try:
                if lo <= pd.Timestamp(ts).date() <= hi and float(val) > 0:
                    return True
            except Exception:
                continue
        return False

    # ── 主入口 ────────────────────────────────────────────────

    def get(
        self,
        symbols:    list[str],
        start:      str,
        end:        str  = None,
        min_rows:   int  = 40,
        auto_update: bool = True,
        force_refresh_recent_days: int = 0,
        allow_stale: bool = False,
    ) -> dict[str, pd.DataFrame]:
        """
        确保数据是最新的，然后返回 {symbol: DataFrame}。
        与 MarketCache.get() 接口兼容，无需修改调用方代码。

        force_refresh_recent_days: 强制重拉最近 N 个交易日(覆盖 yfinance 在
        美东收盘前/后两次拉取产生的"stale-but-corrupted"数据,典型场景如
        MRVL 5/29 volume 13.75M→33.95M 的校正)。N=0 时为现有 incremental 行为。

        allow_stale: True 时跳过"疑似退市/停牌"过滤，只要本地有数据就返回(末日可能偏旧)。
        用于研究/对比视图(如股票对比)——这类场景该像回测一样展示已有历史，不应套用
        选股/实盘的退市过滤。
        """
        end = self._cap_end_for_instance(end)
        if auto_update:
            self.update(symbols, start, end, force_refresh_recent_days=force_refresh_recent_days)
        return self._load(symbols, start, end, min_rows, allow_stale=allow_stale)

    def update(
        self,
        symbols: list[str],
        start: str,
        end: str = None,
        force_refresh_recent_days: int = 0,
        batch_size: int = 100,
        progress_cb=None,
        cancel_event=None,
        check_gaps: bool = False,
        backfill_history: bool = True,
        reference_symbol: str = 'SPY',
        max_symbols: int = 0,
        skip_stale_days: int = 0,
    ) -> bool:
        """
        增量下载：只补充本地没有的日期。
        force_refresh_recent_days > 0 时,强制从 last_trading - N×2 日(留余量给周末)起重拉,
        合并时由 dedup(keep='last') 自动用 fresh 数据覆盖旧值。
        check_gaps=True 时，会先确保基准交易日历（默认 SPY）最新，并额外检测并补齐
        各标的近一年内序列中间丢失的交易日空洞。
        backfill_history=False 时，对已有本地历史的标的不因 earliest > start 而反复全量重拉
        （避免 2022 后上市的新股每次定时更新都被全量下载）。
        max_symbols > 0 时，单次最多拉取 N 只未更新标的（优先补近期活跃股，适合大池分时段补齐防限流）。
        skip_stale_days > 0 时，跳过本地最新日落后目标日超过 D 天（疑似退市/长期停牌）的标的。
        支持 batch_size 分批下载、progress_cb 实时进度回调与 cancel_event 取消。
        返回 True 表示有新数据被写入。
        """
        end = self._cap_end_for_instance(end)
        self._no_data_syms = set()   # 每次 update 重置
        self._yahoo_tripped = False
        self._last_source_counts = {}
        end_date_obj = date.fromisoformat(end)
        stale_cutoff = (
            end_date_obj - timedelta(days=int(skip_stale_days))
            if skip_stale_days and int(skip_stale_days) > 0 else None
        )

        reference_dates: set[date] | None = None
        ref_attempted = False
        if check_gaps:
            # 先确保基准自身是最新，再用基准的真实交易日历检查个股中间空洞
            ref_dl = self._dl_from(
                reference_symbol, start, end,
                force_refresh_recent_days=force_refresh_recent_days,
                backfill_history=backfill_history,
            )
            if ref_dl is not None:
                self._update_items_cascade(
                    [(reference_symbol, ref_dl)],
                    end,
                    force_refresh_recent_days=force_refresh_recent_days,
                    batch_size=1,
                    cancel_event=cancel_event,
                )
                ref_attempted = True
            ref_path = self.stocks_dir / f'{reference_symbol}.parquet'
            if ref_path.exists():
                try:
                    ref_idx = pd.read_parquet(ref_path, columns=['close']).index
                    if not ref_idx.empty:
                        reference_dates = set(ref_idx.date)
                except Exception:
                    reference_dates = None

        pending: list[tuple[str, str, date | None]] = []
        gap_detected = 0
        skipped_stale = 0
        for sym in symbols:
            if ref_attempted and sym == reference_symbol:
                continue
            dl_from = self._dl_from(
                sym, start, end, force_refresh_recent_days,
                reference_dates=reference_dates if sym != reference_symbol else None,
                check_gaps=check_gaps and sym != reference_symbol,
                backfill_history=backfill_history,
            )
            if dl_from is not None:
                latest_d = self._last_date_cache.get(sym)
                if stale_cutoff is not None and sym != reference_symbol and latest_d is not None and latest_d < stale_cutoff:
                    skipped_stale += 1
                    continue
                if check_gaps and reference_dates and sym != reference_symbol:
                    gap_from = self._find_internal_gap_start(sym, reference_dates)
                    if gap_from is not None and dl_from <= gap_from:
                        gap_detected += 1
                pending.append((sym, dl_from, latest_d))

        total_pending = len(pending)
        if max_symbols and int(max_symbols) > 0 and total_pending > int(max_symbols):
            # 优先补近期有交易的活跃股（latest 越近越靠前），其次补缺失股，避免长期停牌股长期霸占名额
            pending.sort(
                key=lambda item: (
                    0 if item[0] == reference_symbol else (1 if item[2] is not None else 2),
                    -(item[2].toordinal()) if item[2] is not None else 0,
                    item[0],
                )
            )
            pending = pending[:int(max_symbols)]
            _logger.info(
                '[DataStore] 启用单次限额：本次仅处理 %d/%d 只待补标的%s',
                len(pending),
                total_pending,
                f'（已跳过长期停牌/退市 {skipped_stale} 只）' if skipped_stale else '',
            )
        elif skipped_stale:
            _logger.info('[DataStore] 已跳过本地落后超 %d 天的标的 %d 只', int(skip_stale_days), skipped_stale)

        items = [(sym, dl_from) for sym, dl_from, _ in pending]

        if not items:
            _logger.info('[DataStore] 数据已是最新，无需下载')
            if progress_cb:
                progress_cb({
                    'phase': 'done',
                    'total_symbols': 0,
                    'completed_symbols': 0,
                    'written_symbols': 0,
                    'failed_symbols': 0,
                    'current_batch': 0,
                    'total_batches': 0,
                    'cancelled': False,
                })
            return False

        gap_note = f'（含中间缺口 {gap_detected} 只）' if gap_detected else ''
        active_chain = [
            self._SOURCE_LABELS.get(src, src)
            for src in self._source_order
            if src != 'ibkr' or self._has_active_ibkr()
        ]
        chain_note = f' | 数据源：{" → ".join(active_chain)}' if active_chain else ''
        _logger.info(f'[DataStore] 需更新 {len(items)} 只{gap_note}{chain_note}')

        written, all_got, all_no_data, cancelled, source_counts = self._update_items_cascade(
            items,
            end,
            force_refresh_recent_days=force_refresh_recent_days,
            batch_size=batch_size,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        self._last_source_counts = source_counts

        # 仅在本次运行内存中标记疑似退市（不写文件、不删 parquet）
        # 条件：其他 symbol 有数据，说明不是网络/限流问题，该 symbol 才被视为疑似退市
        if all_got and all_no_data:
            self._no_data_syms = all_no_data
        if source_counts:
            parts = [f'{self._SOURCE_LABELS.get(k, k)} {v} 只' for k, v in source_counts.items() if v > 0]
            if parts:
                _logger.info('[DataStore] 分源写入汇总：%s', ' · '.join(parts))
        return written > 0

    def _update_items_cascade(
        self,
        items: list[tuple[str, str]],
        end: str,
        force_refresh_recent_days: int = 0,
        batch_size: int = 100,
        progress_cb=None,
        cancel_event=None,
    ) -> tuple[int, set[str], set[str], bool, dict[str, int]]:
        """按 self._source_order 级联拉取并写入；每级仅处理上一级未能成功写入的剩余标的。"""
        total = len(items)
        chunk_size = max(1, int(batch_size or 100))
        remaining: list[tuple[str, str]] = list(items)
        written = 0
        all_got: set[str] = set()
        source_counts: dict[str, int] = {}
        cancelled = False
        refresh = force_refresh_recent_days > 0
        end_ts = pd.Timestamp(end)

        def _emit(phase: str, cur_batch: int, tot_batches: int, done_cnt: int, fail_cnt: int):
            if progress_cb:
                progress_cb({
                    'phase': phase,
                    'total_symbols': total,
                    'completed_symbols': min(total, done_cnt),
                    'written_symbols': written,
                    'failed_symbols': fail_cnt,
                    'current_batch': cur_batch,
                    'total_batches': max(1, tot_batches),
                    'cancelled': cancelled,
                })

        for src in self._source_order:
            if not remaining:
                break
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            if src == 'ibkr':
                if not self._has_active_ibkr():
                    continue
                _logger.info('[DataStore] [IBKR] 尝试补齐 %d 只...', len(remaining))
                next_rem: list[tuple[str, str]] = []
                src_written = 0
                ib_batches = max(1, (len(remaining) + chunk_size - 1) // chunk_size)
                for idx, (sym, dl_from) in enumerate(remaining, start=1):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        next_rem.extend(remaining[idx - 1:])
                        break
                    if not self._has_active_ibkr():
                        _logger.warning('[DataStore] [IBKR] 连接中断或触发限速，剩余 %d 只切换后续备用源', len(remaining) - idx + 1)
                        next_rem.extend(remaining[idx - 1:])
                        break
                    df = self._ibkr_store.fetch_range(sym, dl_from, end)
                    if df is not None and not df.empty:
                        all_got.add(sym)
                        df = df[df.index <= end_ts]
                        if not df.empty and self._save_update(sym, df, refresh, source='ibkr'):
                            written += 1
                            src_written += 1
                        elif self._is_symbol_up_to_date(sym, end):
                            pass
                        else:
                            next_rem.append((sym, dl_from))
                    else:
                        next_rem.append((sym, dl_from))

                    if idx % 20 == 0 or idx == len(remaining):
                        _emit('downloading', min(ib_batches, (idx + chunk_size - 1) // chunk_size), ib_batches, total - len(next_rem) - (len(remaining) - idx), len(next_rem))
                    if self._ibkr_interval > 0 and idx < len(remaining) and self._has_active_ibkr():
                        time.sleep(self._ibkr_interval)
                if src_written:
                    source_counts['ibkr'] = source_counts.get('ibkr', 0) + src_written
                _logger.info('[DataStore] [IBKR] 写入 %d/%d 只%s', src_written, len(remaining), f'，剩余 {len(next_rem)} 只待兜底' if next_rem else '')
                remaining = next_rem

            elif src in ('eastmoney', 'tencent'):
                feed = self._get_fallback_feed()
                label = self._SOURCE_LABELS[src]
                fetch_fn = feed.fetch_eastmoney if src == 'eastmoney' else feed.fetch_tencent
                eligible = [(s, d) for s, d in remaining if not s.startswith('^')]
                skipped_idx = [(s, d) for s, d in remaining if s.startswith('^')]
                if not eligible:
                    continue
                _logger.info('[DataStore] [%s] 尝试补齐 %d 只...', label, len(eligible))
                next_rem = list(skipped_idx)
                src_written = 0
                fb_batches = max(1, (len(eligible) + chunk_size - 1) // chunk_size)

                for b_idx in range(0, len(eligible), chunk_size):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        next_rem.extend(eligible[b_idx:])
                        break
                    chunk = eligible[b_idx:b_idx + chunk_size]
                    with ThreadPoolExecutor(max_workers=4) as ex:
                        futs = {ex.submit(fetch_fn, sym, dl_from, end): (sym, dl_from) for sym, dl_from in chunk}
                        for fut in as_completed(futs):
                            sym, dl_from = futs[fut]
                            try:
                                df = fut.result()
                            except Exception:
                                df = None
                            if df is not None and not df.empty:
                                all_got.add(sym)
                                df = df[df.index <= end_ts]
                                if not df.empty and self._save_update(sym, df, refresh, source=src):
                                    written += 1
                                    src_written += 1
                                    continue
                                if self._is_symbol_up_to_date(sym, end):
                                    continue
                            next_rem.append((sym, dl_from))
                    cur_b = b_idx // chunk_size + 1
                    _emit('downloading', cur_b, fb_batches, total - len(next_rem), len(next_rem))

                feed.flush_cache()
                if src_written:
                    source_counts[src] = source_counts.get(src, 0) + src_written
                _logger.info('[DataStore] [%s] 写入 %d/%d 只%s', label, src_written, len(eligible), f'，剩余 {len(next_rem)} 只待兜底' if next_rem else '')
                remaining = next_rem

            elif src == 'yahoo':
                if self._yahoo_tripped:
                    _logger.warning('[DataStore] [Yahoo] 本轮已熔断，跳过剩余 %d 只', len(remaining))
                    continue
                groups: dict[str, list[str]] = {}
                for sym, dl_from in remaining:
                    groups.setdefault(dl_from, []).append(sym)
                batches: list[tuple[str, list[str]]] = []
                for dl_from, syms in sorted(groups.items()):
                    for i in range(0, len(syms), chunk_size):
                        batches.append((dl_from, syms[i:i + chunk_size]))

                total_batches = len(batches)
                next_rem = []
                src_written = 0
                processed_y = 0
                last_done_batch = 0
                for idx, (dl_from, syms) in enumerate(batches, start=1):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        for _, rest_syms in batches[idx - 1:]:
                            next_rem.extend((s, dl_from) for s in rest_syms)
                        break
                    if self._yahoo_tripped:
                        next_rem.extend((s, dl_from) for s in syms)
                        continue
                    self._last_batch_saved_syms = set()
                    saved, got, no_data = self._download_and_save(
                        syms, dl_from, end,
                        force_refresh_recent_days=force_refresh_recent_days,
                    )
                    saved_syms = self._last_batch_saved_syms or (got if saved == len(got) and saved > 0 else set())
                    written += saved
                    src_written += saved
                    all_got |= got
                    processed_y += len(syms)
                    last_done_batch = idx
                    for s in syms:
                        if s not in saved_syms and not self._is_symbol_up_to_date(s, end):
                            next_rem.append((s, dl_from))
                    _emit('downloading', idx, total_batches, min(total, processed_y + (total - len(remaining))), len(next_rem))

                if src_written:
                    source_counts['yahoo'] = source_counts.get('yahoo', 0) + src_written
                remaining = next_rem
                if cancelled:
                    _emit('cancelled', last_done_batch, total_batches, processed_y + (total - len(items) + len(remaining)) if False else processed_y, len(next_rem))
                    all_no_data = {s for s, _ in remaining if s not in all_got}
                    return written, all_got, all_no_data, True, source_counts

        all_no_data = {s for s, _ in remaining if s not in all_got}
        _emit('cancelled' if cancelled else 'done', 1, 1, total - len(remaining) if cancelled else total, len(remaining))
        return written, all_got, all_no_data, cancelled, source_counts

    def _is_symbol_up_to_date(self, symbol: str, end: str) -> bool:
        latest = self._peek_last_date(self.stocks_dir / f'{symbol}.parquet')
        if latest is None:
            return False
        try:
            return latest >= date.fromisoformat(end)
        except Exception:
            return False

    def load_multi(
        self,
        symbols: list[str],
        start:   str,
        end:     str,
        column:  str = 'close',
    ) -> pd.DataFrame:
        """
        返回 date × symbol 矩阵（单列），用于横截面分析。

        例：
          close = store.load_multi(syms, '2024-01-01', '2024-12-31', 'close')
          spy   = close['SPY']
          corr  = close.corr()
        """
        ts_start = pd.Timestamp(start)
        ts_end   = pd.Timestamp(end)
        frames: dict[str, pd.Series] = {}
        for sym in symbols:
            path = self.stocks_dir / f'{sym}.parquet'
            if not path.exists():
                continue
            df = pd.read_parquet(path, columns=[column])
            df = df[(df.index >= ts_start) & (df.index <= ts_end)]
            if not df.empty:
                frames[sym] = df[column]
        return pd.DataFrame(frames)

    # ── 内部：增量判断 ────────────────────────────────────────

    def _find_internal_gap_start(
        self,
        symbol: str,
        reference_dates: set[date],
        lookback_days: int = 365,
    ) -> str | None:
        """对照基准交易日历，检查该标的近 lookback_days 内是否存在中间缺失交易日。

        若存在缺口，返回 (最早缺失日 - 7天) 以便附带重叠日安全合并；无缺口返回 None。
        """
        if not reference_dates:
            return None
        path = self.stocks_dir / f'{symbol}.parquet'
        if not path.exists():
            return None
        try:
            idx = pd.read_parquet(path, columns=['close']).index
        except Exception:
            return None
        if len(idx) < 2:
            return None

        local_dates = set(idx.date)
        local_earliest = idx.min().date()
        local_latest = idx.max().date()
        ref_max = max(reference_dates)
        win_start = max(local_earliest, ref_max - timedelta(days=lookback_days))
        expected = {d for d in reference_dates if win_start <= d <= local_latest}
        missing = expected - local_dates
        if not missing:
            return None
        first_missing = min(missing)
        dl_start = max(local_earliest, first_missing - timedelta(days=7))
        return dl_start.isoformat()

    def _dl_from(
        self,
        symbol: str,
        requested_start: str,
        end: str,
        force_refresh_recent_days: int = 0,
        reference_dates: set[date] | None = None,
        check_gaps: bool = False,
        backfill_history: bool = True,
    ) -> str | None:
        """
        计算该 symbol 的下载起始日期，返回 None 表示无需下载。

        规则（按优先级顺序）：
          1. 本地无文件                       → 从 requested_start 全量下载
          2. backfill_history=True 且本地最早 > 请求起点 → 从 requested_start 补历史
          3. force_refresh_recent_days > 0    → 从 last_trading - N×2 日重拉
                                                (覆盖 yfinance 校正过的最近 K 线)
          4. 检查尾部缺失（latest < end）与内部空洞（check_gaps=True），取更早的起点
          5. 都完整                           → None（跳过）
        """
        last_trading = self._last_trading_day()
        end_date     = date.fromisoformat(end)
        start_date   = date.fromisoformat(requested_start)

        latest, earliest = self._date_range(symbol)

        if latest is None:
            return requested_start                               # 完全没有数据

        # 先检查历史是否完整（不受 latest 是否最新影响）
        if backfill_history and earliest is not None and earliest > start_date:
            return requested_start                               # 历史不够，向前补

        candidates: list[str] = []

        # 强制刷新最近 N 个交易日(×2 日历日留余量给周末/节假日)
        if force_refresh_recent_days > 0:
            refresh_from = last_trading - timedelta(days=force_refresh_recent_days * 2)
            refresh_from = min(refresh_from, latest - timedelta(days=7))
            if refresh_from <= end_date:
                candidates.append(refresh_from.strftime('%Y-%m-%d'))

        # 尾部落后检查
        target_end = min(end_date, last_trading)
        if latest < target_end:
            candidates.append((latest - timedelta(days=7)).isoformat())

        # 内部交易日空洞检查（例如停服/偶发漏拉导致中间缺了几天但最新日已有）
        if check_gaps and reference_dates:
            gap_from = self._find_internal_gap_start(symbol, reference_dates)
            if gap_from is not None and date.fromisoformat(gap_from) <= end_date:
                candidates.append(gap_from)

        if not candidates:
            return None
        return min(candidates)

    # ── 内部：下载 & 存储 ─────────────────────────────────────

    @staticmethod
    def _detect_yf_rate_limit(symbols: list[str]) -> bool:
        """检查 yfinance 内部错误表是否出现 429 限流错误。"""
        try:
            shared = getattr(yf, 'shared', None)
            errors = getattr(shared, '_ERRORS', None)
            if not isinstance(errors, dict):
                return False
            sym_set = set(symbols)
            for sym, err in errors.items():
                if sym in sym_set:
                    msg = str(err).lower()
                    if 'ratelimit' in msg or 'too many requests' in msg or 'rate limited' in msg or '429' in msg:
                        return True
        except Exception:
            return False
        return False

    def _download_and_save(
        self, symbols: list[str], start: str, end: str,
        force_refresh_recent_days: int = 0,
    ) -> tuple[int, set[str], set[str]]:
        """批量下载并 append-save 到个股 parquet 文件。
        返回 (written, got_data_syms, no_data_syms)：
          got_data_syms  — yfinance 有返回数据（含重复/无新行）的 symbol
          no_data_syms   — yfinance 完全无数据的 symbol
        """
        self._last_batch_saved_syms = set()
        end_exclusive = (date.fromisoformat(end) + timedelta(days=1)).strftime('%Y-%m-%d')
        try:
            shared = getattr(yf, 'shared', None)
            if shared is not None and isinstance(getattr(shared, '_ERRORS', None), dict):
                shared._ERRORS.clear()
        except Exception:
            pass
        try:
            raw = yf.download(
                symbols,
                start=start,
                end=end_exclusive,
                auto_adjust=True,
                progress=True,
                group_by='ticker',
                threads=True,
            )
        except Exception as e:
            msg = str(e).lower()
            if 'ratelimit' in msg or 'too many requests' in msg or 'rate limited' in msg or '429' in msg:
                self._yahoo_tripped = True
                _logger.warning('[DataStore] Yahoo Finance 触发 429 限流，本轮熔断：%s', e)
            else:
                print(f'  [DataStore] 下载失败：{e}')
            return 0, set(), set()   # 整批失败，不标记任何 symbol（网络问题，非退市）

        saved    = 0
        got_syms : set[str] = set()
        bad_syms : set[str] = set()
        saved_syms: set[str] = set()
        collisions: set[str] = set()
        end_ts = pd.Timestamp(end)
        frames = {sym: self._extract(raw, sym, len(symbols)) for sym in symbols}
        fingerprints = {
            sym: pd.util.hash_pandas_object(frame.astype(float))
            for sym, frame in frames.items() if frame is not None and len(frame) >= 3
        }
        if len(fingerprints) > 1:
            hashes = pd.concat(fingerprints)
            repeated = hashes[hashes.duplicated(keep=False)].groupby(level=0).size()
            collisions = set(repeated[repeated >= 3].index)
            if collisions:
                _logger.warning('[DataStore] 批量结果包含重复标的行情，改用逐股请求：%s', sorted(collisions))
                bad_syms.update(collisions)

        for sym, df in frames.items():
            if df is None or sym in bad_syms:
                bad_syms.add(sym)
                continue
            got_syms.add(sym)
            # 硬防线：绝不写入超过 end（已收盘交易日上限）的未收盘/未来 K 线
            df = df[df.index <= end_ts]
            if df.empty:
                continue
            if self._save_update(sym, df, force_refresh_recent_days > 0, source='yahoo'):
                saved += 1
                saved_syms.add(sym)

        rate_limited = self._detect_yf_rate_limit(symbols)
        batch_wiped = len(symbols) >= 3 and len(got_syms) == 0 and not collisions
        if rate_limited or batch_wiped:
            self._yahoo_tripped = True
            _logger.warning(
                '[DataStore] Yahoo Finance 疑似限流或整批无响应（0/%d），本轮熔断并跳过逐股重试',
                len(symbols),
            )
            bad_syms = set(symbols)
        elif bad_syms:
            # 批量下载中空数据的 symbol 并行重试（yfinance 批量偶发空列问题）
            def _retry_one(sym: str):
                try:
                    # download() 的共享结果字典不支持外层并发调用。
                    r = yf.Ticker(sym).history(start=start, end=end_exclusive,
                                               auto_adjust=True, actions=False)
                    return sym, self._extract(r, sym, 1)
                except Exception as exc:
                    msg = str(exc).lower()
                    if 'ratelimit' in msg or 'too many requests' in msg or '429' in msg:
                        self._yahoo_tripped = True
                    return sym, None

            retry_bad: set[str] = set()
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = {ex.submit(_retry_one, s): s for s in sorted(bad_syms)}
                for fut in as_completed(futs, timeout=90):
                    sym, df2 = fut.result()
                    if df2 is None or df2.empty:
                        if frames[sym] is None:
                            retry_bad.add(sym)
                        continue
                    got_syms.add(sym)
                    df2 = df2[df2.index <= end_ts]
                    if df2.empty:
                        continue
                    if self._save_update(sym, df2, force_refresh_recent_days > 0, source='yahoo'):
                        saved += 1
                        saved_syms.add(sym)
            bad_syms = retry_bad

        if bad_syms and not self._yahoo_tripped and got_syms:
            _logger.warning(f'[DataStore] yfinance 无数据（疑似退市）：{sorted(bad_syms)}')
        if saved == 0 and len(got_syms) > 0 and len(bad_syms) == 0:
            _logger.warning(
                '[DataStore] 本批写入 0/%d 只（截至 %s 可能尚未发布收盘价或本地无新增日期）',
                len(symbols), end,
            )
        _logger.info(f'[DataStore] 写入 {saved}/{len(symbols)} 只')
        self._last_batch_saved_syms = saved_syms
        return saved, got_syms, bad_syms

    @staticmethod
    def _invalid_rows(frame: pd.DataFrame) -> pd.Series:
        prices = frame[['open', 'high', 'low', 'close']]
        return (
            ~np.isfinite(prices).all(axis=1) | (prices <= 0).any(axis=1)
            | (prices['high'] + 0.011 < prices.max(axis=1))
            | (prices['low'] - 0.011 > prices.min(axis=1))
            | ~np.isfinite(frame['volume']) | (frame['volume'] < 0)
        )

    @staticmethod
    def _extreme_moves(frame: pd.DataFrame, max_ratio: float = 3) -> pd.Series:
        ratio = frame['close'] / frame['close'].shift()
        adjacent = frame.index.to_series().diff() <= pd.Timedelta(days=7)
        return adjacent & ((ratio > max_ratio) | (ratio < 1 / max_ratio))

    @classmethod
    def _valid_history(cls, frame: pd.DataFrame) -> bool:
        return (not frame.empty and frame.index.is_unique and frame.index.is_monotonic_increasing
                and not cls._invalid_rows(frame).any() and not cls._extreme_moves(frame).any())

    @staticmethod
    def _write_history(path: Path, frame: pd.DataFrame, previous) -> bool:
        frame.index.name = 'date'
        with NamedTemporaryFile(dir=path.parent, suffix='.parquet', delete=False) as temp:
            staged = Path(temp.name)
        try:
            frame.to_parquet(staged)
            current = path.stat() if path.exists() else None
            if (current is None) != (previous is None) or (
                current is not None and (current.st_ino, current.st_size, current.st_mtime_ns)
                != (previous.st_ino, previous.st_size, previous.st_mtime_ns)
            ):
                _logger.warning('[DataStore] %s 已被其他任务更新，保留现有文件', path.stem)
                return False
            os.replace(staged, path)
            return True
        finally:
            staged.unlink(missing_ok=True)

    @classmethod
    def _covers_update(cls, rebuilt: pd.DataFrame | None, old: pd.DataFrame, fresh: pd.DataFrame) -> bool:
        return (
            rebuilt is not None and cls._valid_history(rebuilt)
            and old.index.union(fresh.index).difference(rebuilt.index).empty
            and ((rebuilt.loc[fresh.index, 'close'] / fresh['close'] - 1).abs() <= 0.005).all()
        )

    @staticmethod
    def _calibrate_ibkr_volume(
        old: pd.DataFrame,
        fresh: pd.DataFrame,
        overlap: pd.Index,
        min_scale: float = 0.8,
        max_scale: float = 3.0,
    ) -> pd.DataFrame:
        """用重叠交易日（近 10 日内）的中位数比例把 IBKR RTH 成交量校准到全市场口径。

        IBKR 历史日线成交量不含暗池/TRF，通常仅为全市场合并成交量的 50%~70%；
        直接拼接会导致 volume_surge / VOL_SHRINK_RATIO 失真。^VIX 等零成交量指数跳过校准。
        """
        if len(overlap) == 0 or 'volume' not in old.columns or 'volume' not in fresh.columns:
            return fresh
        recent_ov = overlap.sort_values()[-10:]
        old_v = pd.to_numeric(old.loc[recent_ov, 'volume'], errors='coerce')
        new_v = pd.to_numeric(fresh.loc[recent_ov, 'volume'], errors='coerce')
        valid = (old_v > 0) & (new_v > 0) & np.isfinite(old_v) & np.isfinite(new_v)
        if not valid.any():
            return fresh
        ratios = old_v[valid] / new_v[valid]
        scale = float(ratios.median())
        if not (np.isfinite(scale) and min_scale <= scale <= max_scale):
            return fresh
        calibrated = fresh.copy()
        vol = pd.to_numeric(calibrated['volume'], errors='coerce')
        calibrated['volume'] = np.where(vol > 0, np.rint(vol * scale), vol)
        return calibrated

    def _save_update(
        self,
        symbol: str,
        fresh: pd.DataFrame,
        refresh: bool,
        source: str = 'yahoo',
    ) -> bool:
        path = self.stocks_dir / f'{symbol}.parquet'
        previous = path.stat() if path.exists() else None
        if not self._valid_history(fresh):
            reason = 'OHLC/成交量非法' if self._invalid_rows(fresh).any() else '相邻价格跳变超3倍或索引异常'
            _logger.warning('[DataStore] %s 上游 K 线不合法或价格量级跳变（%s，源=%s），保留现有文件', symbol, reason, source)
            return False
        old = pd.read_parquet(path) if previous is not None else pd.DataFrame()
        if old.empty:
            return self._write_history(path, fresh, previous)

        added = fresh.index.difference(old.index)
        if added.empty and not refresh:
            return False
        overlap = old.index.intersection(fresh.index)
        prices_match = False
        if len(overlap) > 0:
            rel_diff = (fresh.loc[overlap, 'close'] / old.loc[overlap, 'close'] - 1).abs()
            abs_diff = (fresh.loc[overlap, 'close'] - old.loc[overlap, 'close']).abs()
            prices_match = bool(((rel_diff <= 0.005) | (abs_diff <= 0.02)).all())
        if not prices_match:
            if source in ('eastmoney', 'tencent'):
                # 东财/腾讯与 Yahoo 跨年分红复权算法存在细微差异，跨除息整段历史重建仍留给 IBKR/Yahoo
                _logger.warning('[DataStore] %s 备用源（%s）重叠价格不一致，保留现有文件', symbol, source)
                return False
            first = min(old.index[0], fresh.index[0])
            last = max(old.index[-1], fresh.index[-1])
            # 停服多日或跨除息/拆股窗口时，放宽事件检查起点至重叠起点前 30 天，避免漏判复权基准变化
            event_check_start = max(first, min(old.index[-1], fresh.index[0]) - pd.Timedelta(days=30))
            if self._split_in_range(symbol, event_check_start, last) or self._dividend_in_range(symbol, event_check_start, last):
                try:
                    if self._ibkr_store is not None:
                        rebuilt = self._ibkr_store.fetch_df(symbol)
                        if self._covers_update(rebuilt, old, fresh):
                            return self._write_history(path, rebuilt, previous)
                    raw = yf.Ticker(symbol).history(
                        start=first.date().isoformat(), end=(last + pd.Timedelta(days=1)).date().isoformat(),
                        auto_adjust=True, actions=False,
                    )
                    rebuilt = self._extract(raw, symbol, 1)
                    if rebuilt is not None:
                        rebuilt = rebuilt[rebuilt.index <= last]
                    if self._covers_update(rebuilt, old, fresh):
                        return self._write_history(path, rebuilt, previous)
                except Exception as exc:
                    _logger.warning('[DataStore] %s 拆股/除息历史复核失败：%s', symbol, exc)
            _logger.warning('[DataStore] %s 新旧价格基准不一致或缺少重叠，保留现有文件', symbol)
            return False

        if source == 'ibkr':
            fresh = self._calibrate_ibkr_volume(old, fresh, overlap)

        merged = pd.concat([old, fresh if refresh else fresh.loc[added]])
        merged = merged[~merged.index.duplicated(keep='last')].sort_index()
        jumps = self._extreme_moves(merged, max_ratio=1.35)
        jumps &= ~self._extreme_moves(old, max_ratio=1.35).reindex(merged.index, fill_value=False)
        if jumps.any():
            positions = np.flatnonzero(jumps)
            anchors = merged.index[positions].union(merged.index[positions - 1])
            try:
                raw = yf.Ticker(symbol).history(
                    start=anchors[0].date().isoformat(),
                    end=(anchors[-1] + pd.Timedelta(days=1)).date().isoformat(),
                    auto_adjust=True, actions=False,
                )
                verified = self._extract(raw, symbol, 1)
                if (verified is not None and anchors.difference(verified.index).empty
                        and not self._invalid_rows(verified.loc[anchors]).any()
                        and ((verified.loc[anchors, 'close'] / merged.loc[anchors, 'close'] - 1)
                             .abs() <= 0.005).all()):
                    return self._write_history(path, merged, previous)
            except Exception as exc:
                _logger.warning('[DataStore] %s 大幅跳变复核失败：%s', symbol, exc)
            _logger.warning('[DataStore] %s 合并后大幅跳变未经复核，保留现有文件', symbol)
            return False
        return self._write_history(path, merged, previous)

    # ── 内部：读取 ───────────────────────────────────────────

    def _load(
        self,
        symbols:   list[str],
        start:     str,
        end:       str,
        min_rows:  int,
        max_stale: int = 4,   # 最后一条 K 线比 SPY 最新日早超过 N 日历天，视为退市/停牌
        allow_stale: bool = False,  # True=跳过退市过滤(研究/对比视图)，只要本地有数据就返回
    ) -> dict[str, pd.DataFrame]:
        result = {}
        ts_start = pd.Timestamp(start)
        ts_end   = pd.Timestamp(end)
        stale_syms = []

        # 用 SPY 的实际最后 K 线日期作为参考基准（比 _last_trading_day() 更精确，自动处理节假日）
        spy_path = self.stocks_dir / 'SPY.parquet'
        if spy_path.exists():
            spy_idx = pd.read_parquet(spy_path, columns=['close']).index
            ref_date = spy_idx.max() if not spy_idx.empty else pd.Timestamp(self._last_trading_day())
        else:
            ref_date = pd.Timestamp(self._last_trading_day())
        stale_limit = ref_date - pd.Timedelta(days=max_stale)
        # 只有"请求的 end 本身接近今天"时才做 stale 过滤（选股/实盘场景）。
        # 历史回测的 end 早于 stale_limit，退市股的历史数据应当保留参与计算。
        # allow_stale=True（研究/对比视图）则完全不过滤，本地有啥返回啥。
        check_stale = (ts_end >= stale_limit) and not allow_stale
        for sym in symbols:
            # update() 中 yfinance 对此 symbol 无数据（同批其他有）→ 疑似退市，直接过滤
            # 但仅在实盘/选股场景下过滤；历史回测同样放行
            if check_stale and sym in self._no_data_syms:
                stale_syms.append(sym)
                continue
            path = self.stocks_dir / f'{sym}.parquet'
            if not path.exists():
                continue
            # stale 检查：优先用 update()→_date_range() 期间缓存的最新日期；
            # cache miss（如 auto_update=False）时做轻量读，避免为确认 stale 而全量加载
            if check_stale:
                last_dt = self._last_date_cache.get(sym)
                if last_dt is None and sym not in self._last_date_cache:
                    idx = pd.read_parquet(path, columns=['close']).index
                    last_dt = idx[-1].date() if not idx.empty else None
                if last_dt is not None and pd.Timestamp(last_dt) < stale_limit:
                    stale_syms.append(sym)
                    continue
            df_full = pd.read_parquet(path)
            df = df_full[(df_full.index >= ts_start) & (df_full.index <= ts_end)]
            if len(df) < min_rows:
                continue
            result[sym] = df
        if stale_syms:
            _logger.warning(f'[DataStore] 数据过期跳过 {len(stale_syms)} 只（疑似退市/停牌）：{stale_syms}')
        return result

    @staticmethod
    def _peek_last_date(path: Path) -> date | None:
        """读取单个 Parquet 文件最新日期，按 mtime_ns 缓存避免重复 IO。"""
        if not path.exists():
            return None
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return None
        key = str(path)
        cached = _PARQUET_LAST_DATE_MTIME_CACHE.get(key)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        try:
            idx = pd.read_parquet(path, columns=['close']).index
            latest = idx.max().date() if not idx.empty else None
        except Exception:
            latest = None
        _PARQUET_LAST_DATE_MTIME_CACHE[key] = (mtime_ns, latest)
        return latest

    def inspect_freshness(
        self,
        symbols: list[str],
        reference_symbol: str = 'SPY',
    ) -> dict:
        """只读检查股票池与基准的本地行情新鲜度，不触发任何网络请求。"""
        target_date = self._last_trading_day()
        market_status = get_us_market_status()
        spy_date = self._peek_last_date(self.stocks_dir / f'{reference_symbol}.parquet')

        stale_cutoff = target_date - timedelta(days=30)
        up_to_date_count = 0
        behind_recent_count = 0
        long_stale_count = 0
        missing_count = 0
        behind_recent_symbols: list[str] = []
        missing_symbols: list[str] = []
        max_pool_date: date | None = None

        for sym in symbols:
            latest = self._peek_last_date(self.stocks_dir / f'{sym}.parquet')
            if latest is None:
                missing_count += 1
                missing_symbols.append(sym)
                continue
            if max_pool_date is None or latest > max_pool_date:
                max_pool_date = latest
            if latest >= target_date:
                up_to_date_count += 1
            elif latest >= stale_cutoff:
                behind_recent_count += 1
                behind_recent_symbols.append(sym)
            else:
                long_stale_count += 1

        local_as_of = spy_date or max_pool_date
        lag_trading_days = (
            count_us_trading_days_between(local_as_of, target_date)
            if local_as_of is not None else None
        )
        needs_sync = (
            spy_date is None
            or (lag_trading_days is not None and lag_trading_days > 0)
            or missing_count > 0
            or behind_recent_count > 0
        )
        if spy_date is None or (lag_trading_days is not None and lag_trading_days > 0):
            status = 'behind'
        elif missing_count > 0 or behind_recent_count > 0:
            status = 'partial'
        else:
            status = 'up_to_date'

        return {
            'status': status,
            'needs_sync': needs_sync,
            'local_as_of': local_as_of.isoformat() if local_as_of else None,
            'spy_date': spy_date.isoformat() if spy_date else None,
            'target_date': target_date.isoformat(),
            'lag_trading_days': lag_trading_days,
            'total_symbols': len(symbols),
            'up_to_date_count': up_to_date_count,
            'behind_recent_count': behind_recent_count,
            'long_stale_count': long_stale_count,
            'missing_count': missing_count,
            'behind_recent_symbols': behind_recent_symbols,
            'missing_symbols': missing_symbols,
            'market_status': market_status,
        }

    # ── 内部：工具函数 ────────────────────────────────────────

    def _date_range(self, symbol: str) -> tuple[date | None, date | None]:
        """返回 (最新日期, 最早日期)，文件不存在时返回 (None, None)。"""
        path = self.stocks_dir / f'{symbol}.parquet'
        if not path.exists():
            self._last_date_cache[symbol] = None
            return None, None
        # 只读 close 列（parquet 列式存储，比读全部快很多）
        idx = pd.read_parquet(path, columns=['close']).index
        if idx.empty:
            self._last_date_cache[symbol] = None
            return None, None
        latest = idx.max().date()
        self._last_date_cache[symbol] = latest   # 供 _load() stale 检查复用，避免重复读文件
        return latest, idx.min().date()

    @staticmethod
    def _last_trading_day() -> date:
        """返回截至当前美东时间最近一个已收盘的美股交易日（跳过周末与 NYSE 假日）。"""
        return last_closed_us_trading_day()

    @staticmethod
    def _cap_end(end: str = None) -> str:
        """将 end 限制到最近已收盘交易日，防止请求或写入未收盘/未来数据。"""
        cap = DataStore._last_trading_day().strftime('%Y-%m-%d')
        return cap if end is None else min(end, cap)

    def _cap_end_for_instance(self, end: str = None) -> str:
        cap = self._last_trading_day().strftime('%Y-%m-%d')
        return cap if end is None else min(end, cap)

    @staticmethod
    def _extract(raw: pd.DataFrame, sym: str, n: int) -> pd.DataFrame | None:
        """从 yfinance 多 ticker 下载结果中提取单只股票的 OHLCV。"""
        try:
            if n == 1:
                df = raw.copy()
                if isinstance(df.columns, pd.MultiIndex):
                    ticker_level = next((i for i in range(df.columns.nlevels)
                                         if sym in df.columns.get_level_values(i)), None)
                    if ticker_level is None:
                        return None
                    df = df.xs(sym, axis=1, level=ticker_level).copy()
                    df.columns = [c.lower() for c in df.columns]
                else:
                    df.columns = [c.lower() for c in df.columns]
            else:
                df = raw[sym].copy()
                df.columns = [c.lower() for c in df.columns]

            if not df.columns.is_unique:
                return None
            df = df[['open', 'high', 'low', 'close', 'volume']].dropna()
            if df.index.tz is not None:
                df.index = df.index.tz_localize(None)
            return df if not df.empty else None
        except Exception:
            return None

    def probe_benchmark_ready(
        self, target_date: str | date, benchmark: str = 'SPY'
    ) -> tuple[bool, str | None]:
        """预检上游数据源是否已发布 target_date 的完整基准日线。"""
        target_d = date.fromisoformat(target_date) if isinstance(target_date, str) else target_date
        target_str = target_d.strftime('%Y-%m-%d')
        probe_start = (target_d - timedelta(days=7)).strftime('%Y-%m-%d')
        end_exclusive = (target_d + timedelta(days=1)).strftime('%Y-%m-%d')
        target_ts = pd.Timestamp(target_d)

        # 按 source_order 先检查非 Yahoo 源（IBKR / 东方财富 / 腾讯），避免 Yahoo 429 卡死预检
        for src in self._source_order:
            if src == 'ibkr' and self._has_active_ibkr():
                df_ib = self._ibkr_store.fetch_range(benchmark, probe_start, target_str)
                if df_ib is not None and target_ts in df_ib.index and self._valid_history(df_ib.loc[[target_ts]]):
                    return True, None
            elif src in ('eastmoney', 'tencent'):
                feed = self._get_fallback_feed()
                fn = feed.fetch_eastmoney if src == 'eastmoney' else feed.fetch_tencent
                df_fb = fn(benchmark, probe_start, target_str)
                if df_fb is not None and target_ts in df_fb.index and self._valid_history(df_fb.loc[[target_ts]]):
                    feed.flush_cache()
                    return True, None

        if 'yahoo' not in self._source_order:
            return False, f'上游数据源尚未发布 {target_str} 基准 {benchmark} 日线数据，请稍后重试'

        try:
            raw = yf.download(
                [benchmark],
                start=probe_start,
                end=end_exclusive,
                auto_adjust=False,
                progress=False,
                threads=False,
            )
        except Exception as exc:
            _logger.warning('[DataStore] 基准 %s 预检下载失败：%s', benchmark, exc)
            return False, f'无法从 Yahoo Finance 获取基准 {benchmark} 行情，请检查网络或稍后重试'

        if raw is None or raw.empty:
            return False, f'无法从 Yahoo Finance 获取基准 {benchmark} 行情，请检查网络或稍后重试'

        df = raw.copy()
        if isinstance(df.columns, pd.MultiIndex):
            ticker_level = next(
                (i for i in range(df.columns.nlevels) if benchmark in df.columns.get_level_values(i)),
                None,
            )
            if ticker_level is None:
                return False, f'无法从 Yahoo Finance 获取基准 {benchmark} 行情，请检查网络或稍后重试'
            df = df.xs(benchmark, axis=1, level=ticker_level).copy()

        df.columns = [str(c).lower() for c in df.columns]
        if not df.columns.is_unique:
            return False, f'Yahoo Finance 返回的 {target_str} 基准 {benchmark} 日线数据不完整，请稍后重试'

        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df.index = pd.to_datetime(df.index).normalize()

        target_ts = pd.Timestamp(target_d)
        if target_ts not in df.index:
            latest_valid = '未知'
            if 'close' in df.columns:
                valid_close = pd.to_numeric(df['close'], errors='coerce').dropna()
                if not valid_close.empty:
                    latest_valid = valid_close.index.max().date().isoformat()
            return False, f'Yahoo Finance 尚未发布 {target_str} 日线数据（{benchmark} 最新仅至 {latest_valid}），请稍后重试'

        row = df.loc[target_ts]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[-1]

        def _is_valid_pos(col: str) -> bool:
            if col not in row.index:
                return False
            try:
                val = float(row[col])
            except (TypeError, ValueError):
                return False
            return bool(np.isfinite(val) and val > 0)

        if not _is_valid_pos('close') or ('adj close' in row.index and not _is_valid_pos('adj close')):
            return (
                False,
                f'Yahoo Finance 尚未发布 {target_str} 日线收盘价（{benchmark} Close/Adj Close 为空），请稍后重试',
            )

        if not all(_is_valid_pos(c) for c in ('open', 'high', 'low')):
            return False, f'Yahoo Finance 返回的 {target_str} 基准 {benchmark} 日线数据不完整，请稍后重试'

        try:
            vol = float(row['volume']) if 'volume' in row.index else float('nan')
        except (TypeError, ValueError):
            vol = float('nan')
        if not (np.isfinite(vol) and vol >= 0):
            return False, f'Yahoo Finance 返回的 {target_str} 基准 {benchmark} 日线数据不完整，请稍后重试'

        return True, None


# ── CLI：独立运行更新数据 ─────────────────────────────────────

def _parse_source_order(spec: str | None) -> tuple[str, ...]:
    raw = (spec or 'auto').strip().lower()
    if raw in ('', 'auto', 'default'):
        return ('ibkr', 'eastmoney', 'tencent', 'yahoo')
    items = [p.strip() for p in raw.split(',') if p.strip() in _VALID_SOURCES]
    return tuple(dict.fromkeys(items)) or ('ibkr', 'eastmoney', 'tencent', 'yahoo')


def run_cli(argv: list[str] | None = None) -> int:
    import argparse
    import config
    from core import universe as _universe

    logging.basicConfig(level=logging.INFO, format='%(message)s')

    parser = argparse.ArgumentParser(description='美股 Parquet 行情补齐与增量更新工具')
    parser.add_argument('--universe', default='sp500+ndx',
                        help='股票池（默认 sp500+ndx）')
    parser.add_argument('--start', default='2022-01-01',
                        help='新股/首次下载历史起始日期（默认 2022-01-01）')
    parser.add_argument('--end', default=None,
                        help='结束日期（默认最近已收盘美股交易日）')
    parser.add_argument('--include-key-etfs', action='store_true',
                        help='同时补齐关键宽基指数与行业 ETF（SPY/QQQ/IWM/^VIX/11行业ETF）')
    parser.add_argument('--check-gaps', action='store_true',
                        help='对照 SPY 交易日历检测并补齐近一年内丢失的中间交易日空洞')
    parser.add_argument('--full-history', action='store_true',
                        help='同时检查并向前补齐早于本地首日的历史（默认仅增量补尾部与空洞，避免新股反复重拉）')
    parser.add_argument('--force-refresh-recent-days', type=int, default=0,
                        help='强制重拉最近 N 个交易日（用于校正盘后复权/成交量微调）')
    parser.add_argument('--refresh-constituents', action='store_true',
                        help='先联网刷新指数成分股清单（默认优先用本地缓存，缺失时自动联网）')
    parser.add_argument('--max-symbols', type=int, default=0,
                        help='单次最多拉取 N 只未更新标的（0=不限；适合大池分时段错峰补齐防限流）')
    parser.add_argument('--skip-stale-days', type=int, default=0,
                        help='跳过本地最新日落后目标日超过 D 天（疑似退市/长期停牌）的标的（0=不跳过）')
    parser.add_argument('--source', default='auto',
                        help='数据源优先级（默认 auto=ibkr,eastmoney,tencent,yahoo，可指定逗号列表）')
    parser.add_argument('--ib-host', default=config.IB_HOST,
                        help='本地 IB Gateway 主机（默认读取 config.IB_HOST）')
    parser.add_argument('--ib-port', type=int, default=config.IB_PORT,
                        help='本地 IB Gateway 端口（默认读取 config.IB_PORT）')
    parser.add_argument('--ib-client-id', type=int, default=config.IB_CLIENT_ID + 20,
                        help='IBKR 只读拉数 clientId（默认 IB_CLIENT_ID + 20，避免与实盘冲突）')
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    tickers = _universe.get_tickers(args.universe, local_only=not args.refresh_constituents)
    all_syms = list(dict.fromkeys(
        tickers + ['SPY'] + (list(KEY_ETF_SYMBOLS) if args.include_key_etfs else [])
    ))

    source_order = _parse_source_order(args.source)
    ibkr_store = None
    if 'ibkr' in source_order:
        try:
            from core.ibkr_data_store import IBKRDataStore
            candidate = IBKRDataStore()
            candidate.connect(
                host=args.ib_host,
                port=args.ib_port,
                client_id=args.ib_client_id,
                timeout=5,
                readonly=True,
            )
            ibkr_store = candidate
            print(
                f'  [数据源] 已连接本地 IB Gateway ({args.ib_host}:{args.ib_port}, readonly)，'
                f'级联顺序：{" → ".join(_SOURCE_LABELS[s] for s in source_order)}',
                flush=True,
            )
        except Exception as exc:
            fallback_only = [_SOURCE_LABELS[s] for s in source_order if s != 'ibkr']
            print(
                f'  [数据源] 本地 IB Gateway ({args.ib_host}:{args.ib_port}) 不可达（{type(exc).__name__}），'
                f'自动降级：{" → ".join(fallback_only)}',
                flush=True,
            )

    try:
        store = DataStore(ibkr_store=ibkr_store, source_order=source_order)
        before = store.inspect_freshness(tickers)
        target_date = args.end or before.get('target_date')
        print(
            f'\n[美股补齐] 池={args.universe}（{len(all_syms)} 只）| '
            f'本地截止={before.get("local_as_of") or "无"} → 目标收盘日={target_date} | '
            f'待补={before.get("behind_recent_count", 0)} 缺失={before.get("missing_count", 0)} | '
            f'空洞检测={"开启" if args.check_gaps else "关闭"}',
            flush=True,
        )

        # 若目标日为最新已收盘交易日且本地 SPY 落后，预检上游是否已发布；
        # 即使今日尚未发布，也继续尝试补齐历史欠账日（不因最新日未出而卡死多日回补）
        if args.end is None and before.get('target_date'):
            pre_spy = before.get('spy_date')
            if pre_spy is None or pre_spy < before['target_date']:
                ready, reason = store.probe_benchmark_ready(before['target_date'], benchmark='SPY')
                if not ready:
                    print(f'  [提示] {reason}；仍将尝试补齐此前缺失的已收盘交易日...', flush=True)

        stats = {'total': 0, 'written': 0, 'failed': 0}

        def _on_progress(prog: dict):
            stats['total'] = int(prog.get('total_symbols', stats['total']))
            stats['written'] = int(prog.get('written_symbols', stats['written']))
            stats['failed'] = int(prog.get('failed_symbols', stats['failed']))
            if prog.get('phase') == 'downloading':
                print(
                    f'  进度：批次 {prog["current_batch"]}/{prog["total_batches"]} · '
                    f'{prog["completed_symbols"]}/{prog["total_symbols"]} 只（写入 {prog["written_symbols"]}）',
                    flush=True,
                )

        store.update(
            all_syms,
            start=args.start,
            end=args.end,
            force_refresh_recent_days=max(0, int(args.force_refresh_recent_days or 0)),
            batch_size=100,
            progress_cb=_on_progress,
            check_gaps=bool(args.check_gaps),
            backfill_history=bool(args.full_history),
            max_symbols=max(0, int(args.max_symbols or 0)),
            skip_stale_days=max(0, int(args.skip_stale_days or 0)),
        )

        # 增量补齐完全缺失的股票基本信息（受 max_fetch 限速）
        info_updated = 0
        try:
            info_updated = _universe.refresh_missing_stock_info(tickers, max_fetch=80)
        except Exception as exc:
            print(f'  [提示] 补全股票信息跳过：{exc}', flush=True)

        # 清理因子扫描磁盘缓存与旧 unfillable 标记，确保页面立即可见最新行情
        try:
            from web.services import factor_svc
            factor_svc.invalidate_cache()
        except Exception:
            pass
        try:
            unfillable_file = store.root / '.sync_unfillable.json'
            if unfillable_file.exists():
                unfillable_file.unlink(missing_ok=True)
        except Exception:
            pass

        after = store.inspect_freshness(tickers)
        elapsed = round(time.monotonic() - t0, 1)
        src_parts = [
            f'{_SOURCE_LABELS.get(k, k)} {v}'
            for k, v in store._last_source_counts.items() if v > 0
        ]
        src_note = f'（{" / ".join(src_parts)}）' if src_parts else ''
        print(
            f'\n[美股补齐完成] 耗时 {elapsed}s | 写入 {stats["written"]}/{stats["total"]} 只{src_note}'
            + (f' · 未补齐 {stats["failed"]} 只' if stats['failed'] else '')
            + (f' · 补全基本信息 {info_updated} 只' if info_updated else '')
            + f' | 最新={after.get("up_to_date_count")}/{after.get("total_symbols")}'
            + f' · 截止={after.get("local_as_of") or "无"}'
            + f' · 待补={after.get("behind_recent_count", 0)} · 缺失={after.get("missing_count", 0)}',
            flush=True,
        )

        still_behind = int(after.get('behind_recent_count', 0)) + int(after.get('missing_count', 0))
        if stats['total'] > 0 and stats['written'] == 0 and still_behind > 0:
            print(
                f'[美股补齐失败] 本轮共需补齐 {stats["total"]} 只但写入 0 只，仍有 {still_behind} 只未更新（请检查数据源或限流状态）',
                flush=True,
            )
            return 1
        return 0
    finally:
        if ibkr_store is not None:
            try:
                ibkr_store.disconnect()
            except Exception:
                pass


if __name__ == '__main__':
    raise SystemExit(run_cli())
