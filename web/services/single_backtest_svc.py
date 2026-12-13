"""单股回测服务层：异步运行 EMA21 补仓策略（委托 AsyncTaskRepository）。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from web.services.task_store import AsyncTaskRepository

_logger = logging.getLogger(__name__)
_RESULTS_DIR = Path(__file__).resolve().parents[2] / 'data' / 'single_backtest_results'
_repo = AsyncTaskRepository(
    _RESULTS_DIR,
    name='单股回测',
    max_workers=2,
    save_on_error=True,
    init_event_loop=True,
)


def _run_single_worker(task_id: str, params: dict) -> dict:
    short_id = task_id[:8]
    sym = params.get('symbol', '?')
    _logger.info('[单股回测 %s] 启动 %s %s', short_id, sym, params)

    from strategies.ema_pullback import run_ema_pullback_backtest

    result = run_ema_pullback_backtest(
        symbol=params['symbol'].upper(),
        start=params['start'],
        end=params['end'],
        initial_cash=float(params.get('initial_cash', 60_000)),
        base_pct=float(params.get('base_pct', 0.50)),
        add_size_mult=float(params.get('add_size_mult', 0.50)),
        max_adds=int(params.get('max_adds', 2)),
        touch_tol=float(params.get('touch_tol', 0.01)),
        sell_atr_mult=float(params.get('sell_atr_mult', 2.5)),
        stop_ema_period=int(params.get('stop_ema_period', 50)),
        ema_fast=int(params.get('ema_fast', 21)),
        entry_mode=str(params.get('entry_mode', 'rs_momentum')),
    )

    s = result['summaries']['ema_pullback']
    _logger.info(
        '[单股回测 %s] 完成 %s EMA21补仓 ret=%+.1f%% maxDD=%+.1f%% trades=%d',
        short_id, sym, s['total_return'] * 100, s['max_drawdown'] * 100, s['num_trades'],
    )
    return result


def submit(params: dict) -> str:
    """提交一次单股回测，返回 task_id。"""
    return _repo.submit(params, _run_single_worker)


def get_status(task_id: str) -> Optional[dict]:
    return _repo.get_status(task_id)


def get_result(task_id: str) -> Optional[dict]:
    return _repo.get_result(task_id)


def get_history(limit: int = 30) -> list[dict]:
    """最近 N 次任务的摘要列表（用于 UI 历史栏）。"""
    items: list[dict] = []
    for tid, task in _repo.snapshot_items():
        r = task.get('result') or {}
        s = (r.get('summaries') or {}).get('ema_pullback') or {}
        items.append({
            'task_id':      tid,
            'status':       task['status'],
            'created_at':   task['created_at'],
            'symbol':       (task['params'] or {}).get('symbol'),
            'start':        (task['params'] or {}).get('start'),
            'end':          (task['params'] or {}).get('end'),
            'total_return': s.get('total_return'),
            'sharpe':       s.get('sharpe'),
        })
    items.sort(key=lambda x: x['created_at'], reverse=True)
    return items[:limit]
