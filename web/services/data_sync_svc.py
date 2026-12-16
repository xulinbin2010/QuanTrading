"""解耦的行情补数与新鲜度检查服务。

职责：
1. 纯本地只读检查指定股票池的行情截止日、落后交易日数与缺口覆盖率（毫秒级，零网络）。
2. 按需触发分批增量下载（支持进度查询与取消），并仅在收尾补齐完全缺失的股票信息、清理因子扫描缓存。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from core import data_store as _data_store
from core import market_calendar as _market_calendar
from core import universe as _universe
from web.services import factor_svc

_UNFILLABLE_FILE = Path(__file__).resolve().parents[2] / 'data' / '.sync_unfillable.json'

_sync_lock = threading.Lock()
_cancel_event = threading.Event()
_sync_state: dict = {
    'running': False,
    'phase': 'idle',            # idle | constituents | downloading | stock_info | finalizing | done | cancelled | error
    'universe': None,
    'total_symbols': 0,
    'completed_symbols': 0,
    'written_symbols': 0,
    'failed_symbols': 0,
    'current_batch': 0,
    'total_batches': 0,
    'started_at': None,
    'finished_at': None,
    'elapsed_seconds': None,
    'error': None,
    'summary': None,
}


def _load_unfillable_for_date(target_date: str | None) -> set[str]:
    if not target_date or not _UNFILLABLE_FILE.exists():
        return set()
    try:
        raw = json.loads(_UNFILLABLE_FILE.read_text(encoding='utf-8'))
        if raw.get('target_date') != target_date:
            return set()
        return {str(s).upper() for s in (raw.get('symbols') or []) if s}
    except Exception:
        return set()


def _save_unfillable_for_date(target_date: str | None, symbols: set[str]) -> None:
    if not target_date:
        return
    try:
        from core.io_utils import atomic_write_json
        payload = {'target_date': target_date, 'symbols': sorted(symbols)}
        atomic_write_json(_UNFILLABLE_FILE, payload, indent=2)
    except Exception:
        pass


def _is_small_unfillable_minority(remaining: int, total: int, up_to_date: int) -> bool:
    """仅当绝大多数标的最新且遗留数量极少时，才允许标记当期不可补齐，避免全局故障误标全池。"""
    if remaining <= 0:
        return True
    if up_to_date <= 0:
        return False
    if total <= 10:
        return remaining < total
    return remaining <= 20 and (remaining / total) <= 0.10


def get_sync_status() -> dict:
    with _sync_lock:
        return dict(_sync_state)


def get_data_freshness(universe: str = 'sp500+ndx') -> dict:
    """纯本地检查目标股票池的行情新鲜度，附带当前补数任务状态。"""
    universe = _universe.normalize_us_universe(universe)
    tickers = _universe.get_tickers(universe, local_only=True)
    freshness = _data_store.DataStore().inspect_freshness(tickers)
    target_date = freshness.get('target_date')
    behind_syms = list(freshness.get('behind_recent_symbols') or [])
    missing_syms = list(freshness.get('missing_symbols') or [])
    lag_days = freshness.get('lag_trading_days')
    spy_ok = freshness.get('spy_date') is not None and (lag_days is not None and lag_days <= 0)
    unfillable_all = _load_unfillable_for_date(target_date) if spy_ok else set()

    behind_unfillable = [s for s in behind_syms if s in unfillable_all]
    missing_unfillable = [s for s in missing_syms if s in unfillable_all]
    unfillable_syms = list(dict.fromkeys(behind_unfillable + missing_unfillable))

    actionable_behind = max(0, int(freshness.get('behind_recent_count', 0)) - len(behind_unfillable))
    actionable_missing = max(0, int(freshness.get('missing_count', 0)) - len(missing_unfillable))

    if spy_ok and actionable_behind == 0 and actionable_missing == 0:
        freshness['status'] = 'up_to_date'
        freshness['needs_sync'] = False

    freshness['unfillable_symbols'] = unfillable_syms
    freshness['unfillable_count'] = len(unfillable_syms)
    freshness['universe'] = universe
    freshness['sync'] = get_sync_status()
    return freshness


def start_sync(
    universe: str = 'sp500+ndx',
    refresh_constituents: bool = False,
    force_refresh_recent_days: int = 0,
) -> dict:
    """在后台启动分批增量补数任务。若已有任务运行中则直接返回当前状态。"""
    universe = _universe.normalize_us_universe(universe)
    with _sync_lock:
        if _sync_state['running']:
            return dict(_sync_state)
        _cancel_event.clear()
        _sync_state.update({
            'running': True,
            'phase': 'constituents',
            'universe': universe,
            'total_symbols': 0,
            'completed_symbols': 0,
            'written_symbols': 0,
            'failed_symbols': 0,
            'current_batch': 0,
            'total_batches': 0,
            'started_at': datetime.now().astimezone().isoformat(timespec='seconds'),
            'finished_at': None,
            'elapsed_seconds': None,
            'error': None,
            'summary': None,
        })
        snapshot = dict(_sync_state)

    threading.Thread(
        target=_run_sync_worker,
        args=(universe, refresh_constituents, int(force_refresh_recent_days or 0)),
        daemon=True,
    ).start()
    return snapshot


def cancel_sync() -> dict:
    """请求取消正在运行的补数任务（将在当前批次完成后安全停止）。"""
    _cancel_event.set()
    with _sync_lock:
        if _sync_state['running']:
            _sync_state['summary'] = '已请求取消，等待当前批次安全结束...'
        return dict(_sync_state)


def _run_sync_worker(
    universe: str,
    refresh_constituents: bool,
    force_refresh_recent_days: int,
) -> None:
    started = time.monotonic()
    try:
        tickers = _universe.get_tickers(universe, local_only=not refresh_constituents)
        all_syms = list(dict.fromkeys(tickers + ['SPY']))

        start_day = date.today() - timedelta(days=300)
        while not _market_calendar.is_us_trading_day(start_day):
            start_day += timedelta(days=1)
        start_date = start_day.strftime('%Y-%m-%d')

        def _on_progress(prog: dict) -> None:
            with _sync_lock:
                if prog.get('phase') == 'downloading':
                    _sync_state['phase'] = 'downloading'
                _sync_state['total_symbols'] = int(prog.get('total_symbols', 0))
                _sync_state['completed_symbols'] = int(prog.get('completed_symbols', 0))
                _sync_state['written_symbols'] = int(prog.get('written_symbols', 0))
                _sync_state['failed_symbols'] = int(prog.get('failed_symbols', 0))
                _sync_state['current_batch'] = int(prog.get('current_batch', 0))
                _sync_state['total_batches'] = int(prog.get('total_batches', 0))

        store = _data_store.DataStore(source_order=('eastmoney', 'tencent', 'yahoo'))
        pre_freshness = store.inspect_freshness(tickers)
        pre_target = pre_freshness.get('target_date')
        pre_spy = pre_freshness.get('spy_date')
        if force_refresh_recent_days == 0 and pre_target and (pre_spy is None or pre_spy < pre_target):
            with _sync_lock:
                _sync_state['phase'] = 'checking'
            ready, reason = store.probe_benchmark_ready(pre_target, benchmark='SPY')
            if not ready:
                elapsed = round(time.monotonic() - started, 2)
                finished_at = datetime.now().astimezone().isoformat(timespec='seconds')
                with _sync_lock:
                    _sync_state['running'] = False
                    _sync_state['phase'] = 'error'
                    _sync_state['error'] = reason or f'Yahoo Finance 尚未发布 {pre_target} 日线数据'
                    _sync_state['summary'] = None
                    _sync_state['finished_at'] = finished_at
                    _sync_state['elapsed_seconds'] = elapsed
                return

        store.update(
            all_syms,
            start=start_date,
            end=None,
            force_refresh_recent_days=force_refresh_recent_days,
            batch_size=100,
            progress_cb=_on_progress,
            cancel_event=_cancel_event,
        )

        cancelled = _cancel_event.is_set()
        info_updated = 0
        if not cancelled:
            with _sync_lock:
                _sync_state['phase'] = 'stock_info'
            info_updated = _universe.refresh_missing_stock_info(tickers, max_fetch=80)

        with _sync_lock:
            _sync_state['phase'] = 'finalizing'

        # 无论是否取消，只要有批次写盘就清理旧的因子扫描缓存，避免与本地数据脱节
        factor_svc.invalidate_cache()
        freshness = store.inspect_freshness(tickers)
        target_date = freshness.get('target_date')
        lag_days = freshness.get('lag_trading_days')
        spy_ok = freshness.get('spy_date') is not None and (lag_days is not None and lag_days <= 0)
        total_symbols = int(freshness.get('total_symbols') or 0)
        up_to_date_count = int(freshness.get('up_to_date_count') or 0)
        still_missing_or_behind = set(freshness.get('behind_recent_symbols') or []) | set(freshness.get('missing_symbols') or [])
        unfillable_syms: list[str] = []
        if not cancelled and target_date:
            if spy_ok and _is_small_unfillable_minority(len(still_missing_or_behind), total_symbols, up_to_date_count):
                prev_unfillable = _load_unfillable_for_date(target_date)
                # 仅在基准已最新且遗留极少数时记录当期不可补，避免大面积故障污染名单
                checked_set = set(tickers)
                next_unfillable = (prev_unfillable - checked_set) | still_missing_or_behind
                _save_unfillable_for_date(target_date, next_unfillable)
                unfillable_syms = sorted(still_missing_or_behind)

        elapsed = round(time.monotonic() - started, 2)
        finished_at = datetime.now().astimezone().isoformat(timespec='seconds')

        with _sync_lock:
            written = _sync_state['written_symbols']
            failed = _sync_state['failed_symbols']
            _sync_state['running'] = False
            _sync_state['finished_at'] = finished_at
            _sync_state['elapsed_seconds'] = elapsed
            as_of_str = freshness.get('local_as_of') or '未知'
            if cancelled:
                _sync_state['phase'] = 'cancelled'
                _sync_state['summary'] = f'已取消（已完成 {_sync_state["completed_symbols"]}/{_sync_state["total_symbols"]} 只，写入 {written} 只）'
            elif not spy_ok:
                _sync_state['phase'] = 'error'
                _sync_state['error'] = (
                    f'基准 SPY 未能更新至 {target_date or "目标交易日"}（当前截止 {as_of_str}），'
                    'Yahoo Finance 可能尚未发布当日收盘价，请稍后重试'
                )
                _sync_state['summary'] = None
            elif _sync_state['total_symbols'] == 0 and not unfillable_syms and not still_missing_or_behind:
                _sync_state['phase'] = 'done'
                _sync_state['summary'] = f'本地行情已最新（截止 {as_of_str}），无需补齐'
            else:
                _sync_state['phase'] = 'done'
                extra = f' · 补全基本面 {info_updated} 只' if info_updated else ''
                fail_note = f' · 无数据 {failed} 只' if failed else ''
                keep_note = ''
                if unfillable_syms:
                    preview = ', '.join(unfillable_syms[:5]) + ('...' if len(unfillable_syms) > 5 else '')
                    keep_note = f' · 上游异常保留旧档 {len(unfillable_syms)} 只（{preview}）'
                elif still_missing_or_behind:
                    keep_note = f' · 仍有 {len(still_missing_or_behind)} 只待补齐（疑似上游限流，请稍后重试）'
                _sync_state['summary'] = f'补齐完成：写入 {written} 只{fail_note}{keep_note}{extra}，当前截止 {as_of_str}'
    except Exception as exc:
        with _sync_lock:
            _sync_state['running'] = False
            _sync_state['phase'] = 'error'
            _sync_state['error'] = str(exc) or type(exc).__name__
            _sync_state['finished_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
            _sync_state['elapsed_seconds'] = round(time.monotonic() - started, 2)
