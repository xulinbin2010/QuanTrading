"""A 股分板块数据新鲜度检查与后台分批增量补齐服务。"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from core.cn_data_store import AStockDataStore
from core.cn_market import cn_market_status, get_board_config, latest_cn_closed_trading_day
from core.cn_universe import get_cn_tickers

_UNFILLABLE_FILE = Path(__file__).resolve().parents[2] / 'data' / '.cn_sync_unfillable.json'

_sync_lock = threading.Lock()
_cancel_event = threading.Event()
_sync_state: dict = {
    'running': False,
    'phase': 'idle',            # idle | constituents | downloading | done | cancelled | error
    'board': None,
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


def _load_cn_unfillable_for_date(board: str, target_date: str | None) -> set[str]:
    if not target_date or not _UNFILLABLE_FILE.exists():
        return set()
    try:
        raw = json.loads(_UNFILLABLE_FILE.read_text(encoding='utf-8'))
        entry = raw.get(board) if isinstance(raw, dict) else None
        if not isinstance(entry, dict) or entry.get('target_date') != target_date:
            return set()
        return {str(s).strip() for s in (entry.get('symbols') or []) if s}
    except Exception:
        return set()


def _save_cn_unfillable_for_date(board: str, target_date: str | None, symbols: set[str]) -> None:
    if not target_date:
        return
    try:
        raw: dict = {}
        if _UNFILLABLE_FILE.exists():
            try:
                loaded = json.loads(_UNFILLABLE_FILE.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        raw[board] = {'target_date': target_date, 'symbols': sorted(symbols)}
        _UNFILLABLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _UNFILLABLE_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception:
        pass


def _is_small_unfillable_minority(remaining: int, total: int, up_to_date: int) -> bool:
    """仅当基准最新、绝大多数标的最新且残留极少数时（典型：当日停牌），记为当期无数据豁免。"""
    if remaining <= 0:
        return True
    if up_to_date <= 0:
        return False
    if total <= 10:
        return remaining < total
    return remaining <= 20 and (remaining / total) <= 0.10


def record_cn_unfillable_after_sync(board: str, store: AStockDataStore | None = None) -> list[str]:
    """在一次完整补齐结束后，将基准已最新但仍无当日数据的极少数标的（如当日停牌）记为当期豁免。"""
    bcfg = get_board_config(board)
    tickers = get_cn_tickers(board, local_only=True)
    st = store or AStockDataStore()
    target_day = latest_cn_closed_trading_day()
    target_str = target_day.isoformat()
    bench_date = st.peek_last_date(f'_idx_{bcfg["benchmark"]}')
    bench_ok = bench_date is not None and (target_day - bench_date).days <= 0
    if not bench_ok:
        return []

    up_to_date = 0
    still_actionable: set[str] = set()
    for code in tickers:
        last_d = st.peek_last_date(code)
        if last_d is None:
            still_actionable.add(code)
            continue
        gap_days = (target_day - last_d).days
        if gap_days <= 0:
            up_to_date += 1
        elif gap_days <= 30:
            still_actionable.add(code)

    if _is_small_unfillable_minority(len(still_actionable), len(tickers), up_to_date):
        _save_cn_unfillable_for_date(board, target_str, still_actionable)
        return sorted(still_actionable)
    return []


def get_cn_sync_status() -> dict:
    with _sync_lock:
        return dict(_sync_state)


def get_cn_freshness(board: str = 'main') -> dict:
    """纯本地秒级检查指定 A 股板块的行情新鲜度（长期停牌/退市 >30 天及当期停牌豁免不触发待补）。"""
    bcfg = get_board_config(board)
    tickers = get_cn_tickers(board, local_only=True)
    store = AStockDataStore()

    mkt = cn_market_status()
    target_day = latest_cn_closed_trading_day()
    target_str = target_day.isoformat()
    bench_date = store.peek_last_date(f'_idx_{bcfg["benchmark"]}')
    bench_ok = bench_date is not None and (target_day - bench_date).days <= 0

    up_to_date = 0
    behind_recent_syms: list[str] = []
    long_stale_syms: list[str] = []
    missing_syms: list[str] = []
    latest_dates: list[date] = []

    for code in tickers:
        last_d = store.peek_last_date(code)
        if last_d is None:
            missing_syms.append(code)
            continue
        latest_dates.append(last_d)
        gap_days = (target_day - last_d).days
        if gap_days <= 0:
            up_to_date += 1
        elif gap_days <= 30:
            behind_recent_syms.append(code)
        else:
            long_stale_syms.append(code)

    unfillable_set = _load_cn_unfillable_for_date(board, target_str) if bench_ok else set()
    unfillable_syms = list(dict.fromkeys(
        [s for s in behind_recent_syms if s in unfillable_set]
        + [s for s in missing_syms if s in unfillable_set]
    ))
    actionable_behind = [s for s in behind_recent_syms if s not in unfillable_set]
    actionable_missing = [s for s in missing_syms if s not in unfillable_set]

    local_as_of = max(latest_dates) if latest_dates else None
    # 与美股保持一致：超过 30 天未更新的长期停牌/退市股（long_stale）以及已确认当日停牌豁免股不触发待补
    needs_sync = (not bench_ok) or len(actionable_behind) > 0 or len(actionable_missing) > 0

    if not tickers or (up_to_date == 0 and len(missing_syms) == len(tickers)):
        status = 'empty'
    elif not needs_sync:
        status = 'up_to_date'
    elif up_to_date > 0:
        status = 'partial'
    else:
        status = 'behind'

    lag_days = 0
    if local_as_of and local_as_of < target_day:
        cur = local_as_of + timedelta(days=1)
        while cur <= target_day:
            if cur.weekday() < 5:
                lag_days += 1
            cur += timedelta(days=1)

    return {
        'board': board,
        'board_name': bcfg['name'],
        'benchmark': bcfg['benchmark'],
        'benchmark_name': bcfg['benchmark_name'],
        'bench_date': bench_date.isoformat() if bench_date else None,
        'status': status,
        'needs_sync': needs_sync,
        'local_as_of': local_as_of.isoformat() if local_as_of else None,
        'target_date': target_str,
        'lag_trading_days': lag_days,
        'total_symbols': len(tickers),
        'up_to_date_count': up_to_date,
        'behind_recent_count': len(actionable_behind),
        'long_stale_count': len(long_stale_syms),
        'missing_count': len(actionable_missing),
        'behind_recent_symbols': actionable_behind,
        'missing_symbols': actionable_missing,
        'long_stale_symbols': long_stale_syms,
        'unfillable_symbols': unfillable_syms,
        'unfillable_count': len(unfillable_syms),
        'market_status': mkt,
        'sync': get_cn_sync_status(),
    }


def start_cn_sync(board: str = 'main', refresh_constituents: bool = False) -> dict:
    """后台启动指定板块增量补数任务。"""
    get_board_config(board)
    with _sync_lock:
        if _sync_state['running']:
            return dict(_sync_state)
        _cancel_event.clear()
        _sync_state.update({
            'running': True,
            'phase': 'constituents',
            'board': board,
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
        snap = dict(_sync_state)

    threading.Thread(
        target=_run_cn_sync_worker,
        args=(board, bool(refresh_constituents)),
        daemon=True,
    ).start()
    return snap


def cancel_cn_sync() -> dict:
    _cancel_event.set()
    with _sync_lock:
        if _sync_state['running']:
            _sync_state['summary'] = '已请求取消，等待当前批次安全结束...'
        return dict(_sync_state)


def _run_cn_sync_worker(board: str, refresh_constituents: bool) -> None:
    started = time.monotonic()
    try:
        bcfg = get_board_config(board)
        tickers = get_cn_tickers(board, local_only=not refresh_constituents)
        store = AStockDataStore()
        start_str = (date.today() - timedelta(days=540)).strftime('%Y-%m-%d')

        # 1. 先更新基准指数
        store.get_index(bcfg['benchmark'], start=start_str, auto_update=True)

        target_day = latest_cn_closed_trading_day()
        need_codes = [
            c for c in tickers
            if (store.peek_last_date(c) is None or store.peek_last_date(c) < target_day)
        ]

        batch_size = 20
        total_batches = max(1, (len(need_codes) + batch_size - 1) // batch_size) if need_codes else 0
        with _sync_lock:
            _sync_state['phase'] = 'downloading'
            _sync_state['total_symbols'] = len(need_codes)
            _sync_state['total_batches'] = total_batches

        completed = 0
        written = 0
        failed = 0
        cancelled = False

        for bi in range(total_batches):
            if _cancel_event.is_set():
                cancelled = True
                break
            chunk = need_codes[bi * batch_size: (bi + 1) * batch_size]
            res = store.get(chunk, start=start_str, min_rows=1, auto_update=True, max_workers=8)
            completed += len(chunk)
            written += len(res)
            failed += max(0, len(chunk) - len(res))
            with _sync_lock:
                _sync_state['completed_symbols'] = completed
                _sync_state['written_symbols'] = written
                _sync_state['failed_symbols'] = failed
                _sync_state['current_batch'] = bi + 1

        if not cancelled:
            record_cn_unfillable_after_sync(board, store=store)

        try:
            from web.services import cn_scan_svc
            cn_scan_svc.invalidate_cn_scan_cache(board)
        except Exception:
            pass

        elapsed = round(time.monotonic() - started, 1)
        with _sync_lock:
            _sync_state['running'] = False
            _sync_state['phase'] = 'cancelled' if cancelled else 'done'
            _sync_state['finished_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
            _sync_state['elapsed_seconds'] = elapsed
            _sync_state['summary'] = (
                f'已取消（已完成 {completed}/{len(need_codes)}）'
                if cancelled
                else f'{bcfg["name"]} 同步完成：写入 {written} 只，失败 {failed} 只，耗时 {elapsed}s'
            )
    except Exception as exc:
        elapsed = round(time.monotonic() - started, 1)
        with _sync_lock:
            _sync_state['running'] = False
            _sync_state['phase'] = 'error'
            _sync_state['error'] = str(exc) or type(exc).__name__
            _sync_state['finished_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
            _sync_state['elapsed_seconds'] = elapsed
