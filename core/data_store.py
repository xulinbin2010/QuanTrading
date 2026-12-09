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


class DataStore:
    """
    Parquet-based 本地 OHLCV 数据存储。

    - stocks/{SYMBOL}.parquet  : 个股全历史，index=date（DatetimeIndex）

    核心方法：
      get(symbols, start, end)       → dict[str, DataFrame]   # 主入口，自动增量更新
      update(symbols, start, end)                              # 仅下载缺失部分
      load_multi(symbols, start, end) → DataFrame             # date×symbol 横截面矩阵
    """

    def __init__(self, data_dir: str | Path = 'data', ibkr_store=None):
        self.root       = Path(data_dir)
        self.stocks_dir = self.root / 'stocks'
        self.stocks_dir.mkdir(parents=True, exist_ok=True)
        # update() 期间发现 yfinance 无数据（同批其他有数据）的 symbol，_load() 直接过滤
        self._no_data_syms: set[str] = set()
        # update()→_date_range() 期间缓存各 symbol 的最新日期，_load() 复用避免重复读文件
        self._last_date_cache: dict[str, 'date | None'] = {}
        # 可选：IBKRDataStore 实例，用于复权历史重建的备选源
        self._ibkr_store = ibkr_store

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
    ) -> bool:
        """
        增量下载：只补充本地没有的日期。
        force_refresh_recent_days > 0 时,强制从 last_trading - N×2 日(留余量给周末)起重拉,
        合并时由 dedup(keep='last') 自动用 fresh 数据覆盖旧值。
        check_gaps=True 时，会先确保基准交易日历（默认 SPY）最新，并额外检测并补齐
        各标的近一年内序列中间丢失的交易日空洞。
        backfill_history=False 时，对已有本地历史的标的不因 earliest > start 而反复全量重拉
        （避免 2022 后上市的新股每次定时更新都被全量下载）。
        支持 batch_size 分批下载、progress_cb 实时进度回调与 cancel_event 取消。
        返回 True 表示有新数据被写入。
        """
        end = self._cap_end_for_instance(end)
        self._no_data_syms = set()   # 每次 update 重置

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
                self._download_and_save(
                    [reference_symbol], ref_dl, end,
                    force_refresh_recent_days=force_refresh_recent_days,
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

        groups: dict[str, list[str]] = {}
        gap_detected = 0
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
                if check_gaps and reference_dates and sym != reference_symbol:
                    gap_from = self._find_internal_gap_start(sym, reference_dates)
                    if gap_from is not None and dl_from <= gap_from:
                        gap_detected += 1
                groups.setdefault(dl_from, []).append(sym)

        if not groups:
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

        # 将各起始日分组进一步按 batch_size 切块，以便可控进度反馈与随时取消
        chunk_size = max(1, int(batch_size or 100))
        batches: list[tuple[str, list[str]]] = []
        for dl_from, syms in sorted(groups.items()):
            for i in range(0, len(syms), chunk_size):
                batches.append((dl_from, syms[i:i + chunk_size]))

        total = sum(len(b[1]) for b in batches)
        total_batches = len(batches)
        gap_note = f'（含中间缺口 {gap_detected} 只）' if gap_detected else ''
        _logger.info(f'[DataStore] 需更新 {total} 只{gap_note}，分 {total_batches} 批下载...')
        written     = 0
        completed   = 0
        all_got     : set[str] = set()   # yfinance 有返回数据（含重复）的 symbol
        all_no_data : set[str] = set()   # yfinance 完全无数据的 symbol
        cancelled = False

        for idx, (dl_from, syms) in enumerate(batches, start=1):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            saved, got, no_data = self._download_and_save(
                syms, dl_from, end,
                force_refresh_recent_days=force_refresh_recent_days,
            )
            written     += saved
            completed   += len(syms)
            all_got     |= got
            all_no_data |= no_data
            if progress_cb:
                progress_cb({
                    'phase': 'downloading',
                    'total_symbols': total,
                    'completed_symbols': completed,
                    'written_symbols': written,
                    'failed_symbols': len(all_no_data),
                    'current_batch': idx,
                    'total_batches': total_batches,
                    'cancelled': False,
                })

        # 仅在本次运行内存中标记疑似退市（不写文件、不删 parquet）
        # 条件：其他 symbol 有数据，说明不是网络问题，该 symbol 才被视为疑似退市
        if all_got and all_no_data:
            self._no_data_syms = all_no_data
        if progress_cb:
            progress_cb({
                'phase': 'cancelled' if cancelled else 'done',
                'total_symbols': total,
                'completed_symbols': completed,
                'written_symbols': written,
                'failed_symbols': len(all_no_data),
                'current_batch': total_batches if not cancelled else idx - 1,
                'total_batches': total_batches,
                'cancelled': cancelled,
            })
        return written > 0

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

    def _download_and_save(
        self, symbols: list[str], start: str, end: str,
        force_refresh_recent_days: int = 0,
    ) -> tuple[int, set[str], set[str]]:
        """批量下载并 append-save 到个股 parquet 文件。
        返回 (written, got_data_syms, no_data_syms)：
          got_data_syms  — yfinance 有返回数据（含重复/无新行）的 symbol
          no_data_syms   — yfinance 完全无数据的 symbol
        """
        end_exclusive = (date.fromisoformat(end) + timedelta(days=1)).strftime('%Y-%m-%d')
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
            print(f'  [DataStore] 下载失败：{e}')
            return 0, set(), set()   # 整批失败，不标记任何 symbol（网络问题，非退市）

        saved    = 0
        got_syms : set[str] = set()
        bad_syms : set[str] = set()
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
            saved += self._save_update(sym, df, force_refresh_recent_days > 0)

        # 批量下载中空数据的 symbol 并行重试（yfinance 批量偶发空列问题）
        if bad_syms:
            def _retry_one(sym: str):
                try:
                    # download() 的共享结果字典不支持外层并发调用。
                    r = yf.Ticker(sym).history(start=start, end=end_exclusive,
                                               auto_adjust=True, actions=False)
                    return sym, self._extract(r, sym, 1)
                except Exception:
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
                    saved += self._save_update(sym, df2, force_refresh_recent_days > 0)
            bad_syms = retry_bad

        if bad_syms:
            _logger.warning(f'[DataStore] yfinance 无数据（疑似退市）：{sorted(bad_syms)}')
        if saved == 0 and len(got_syms) > 0 and len(bad_syms) == 0:
            _logger.warning(
                '[DataStore] 本批写入 0/%d 只（截至 %s 可能尚未发布收盘价或本地无新增日期）',
                len(symbols), end,
            )
        _logger.info(f'[DataStore] 写入 {saved}/{len(symbols)} 只')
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

    def _save_update(self, symbol: str, fresh: pd.DataFrame, refresh: bool) -> bool:
        path = self.stocks_dir / f'{symbol}.parquet'
        previous = path.stat() if path.exists() else None
        if not self._valid_history(fresh):
            _logger.warning('[DataStore] %s 上游 K 线不合法或价格量级跳变，保留现有文件', symbol)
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
        """预检 Yahoo Finance 是否已发布 target_date 的完整基准日线（含 Close/Adj Close）。"""
        target_d = date.fromisoformat(target_date) if isinstance(target_date, str) else target_date
        target_str = target_d.strftime('%Y-%m-%d')
        probe_start = (target_d - timedelta(days=7)).strftime('%Y-%m-%d')
        end_exclusive = (target_d + timedelta(days=1)).strftime('%Y-%m-%d')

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

def run_cli(argv: list[str] | None = None) -> int:
    import argparse
    import time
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
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    tickers = _universe.get_tickers(args.universe, local_only=not args.refresh_constituents)
    all_syms = list(dict.fromkeys(
        tickers + ['SPY'] + (list(KEY_ETF_SYMBOLS) if args.include_key_etfs else [])
    ))

    store = DataStore()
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
    print(
        f'\n[美股补齐完成] 耗时 {elapsed}s | 写入 {stats["written"]}/{stats["total"]} 只'
        + (f' · 无数据 {stats["failed"]} 只' if stats['failed'] else '')
        + (f' · 补全基本信息 {info_updated} 只' if info_updated else '')
        + f' | 最新={after.get("up_to_date_count")}/{after.get("total_symbols")}'
        + f' · 截止={after.get("local_as_of") or "无"}'
        + f' · 待补={after.get("behind_recent_count", 0)} · 缺失={after.get("missing_count", 0)}',
        flush=True,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(run_cli())
