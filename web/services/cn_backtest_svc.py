"""A 股回测异步任务服务与历史记录持久化（data/cn_backtest_results/）。"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from core.cn_backtest import run_cn_backtest

_logger = logging.getLogger(__name__)
_RESULTS_DIR = Path(__file__).resolve().parents[2] / 'data' / 'cn_backtest_results'

_tasks: dict[str, dict] = {}
_lock = threading.Lock()
_history_loaded = False


def _save_task(task_id: str, task: dict) -> None:
    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    fp = _RESULTS_DIR / f'{task_id}.json'
    payload = {
        'task_id': task_id,
        'status': task['status'],
        'created_at': task['created_at'],
        'params': task['params'],
        'result': task.get('result'),
        'error': task.get('error'),
    }
    fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def _load_history_from_disk() -> None:
    global _history_loaded
    with _lock:
        if _history_loaded:
            return
        _history_loaded = True
    if not _RESULTS_DIR.exists():
        return
    for fp in sorted(_RESULTS_DIR.glob('*.json')):
        try:
            data = json.loads(fp.read_text(encoding='utf-8'))
            tid = data['task_id']
            with _lock:
                if tid not in _tasks:
                    _tasks[tid] = {
                        'status': data['status'],
                        'progress': 1.0 if data['status'] == 'completed' else 0.0,
                        'result': data.get('result'),
                        'error': data.get('error'),
                        'created_at': data['created_at'],
                        'params': data.get('params', {}),
                    }
        except Exception:
            pass


def submit_cn_backtest(params: dict) -> str:
    task_id = str(uuid.uuid4())
    with _lock:
        _tasks[task_id] = {
            'status': 'pending',
            'progress': 0.0,
            'result': None,
            'error': None,
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'params': params,
        }
    threading.Thread(target=_run_worker, args=(task_id, params), daemon=True).start()
    return task_id


def _run_worker(task_id: str, params: dict) -> None:
    with _lock:
        _tasks[task_id]['status'] = 'running'
    try:
        res = run_cn_backtest(
            board=params.get('board', 'main'),
            strategy=params.get('strategy', 'cn_rs_momentum'),
            period=params.get('period', '1y'),
            start=params.get('start') or None,
            end=params.get('end') or None,
            initial_cash=float(params.get('initial_cash', 500_000.0)),
            max_positions=params.get('max_positions'),
            position_pct=params.get('position_pct'),
            stop_loss_pct=params.get('stop_loss_pct'),
            atr_stop_multiplier=params.get('atr_stop_multiplier'),
            trail_activate_pct=params.get('trail_activate_pct'),
            trail_stop_pct=params.get('trail_stop_pct'),
            rs_period=params.get('rs_period'),
            rebalance_days=params.get('rebalance_days'),
            rotation_top_n=params.get('rotation_top_n'),
            regime_enabled=bool(params.get('regime_enabled', True)),
            breadth_override_pct=params.get('breadth_override_pct'),
            force_flat_in_bear=bool(params.get('force_flat_in_bear', False)),
            daily=True,
        )
        with _lock:
            _tasks[task_id]['result'] = res
            _tasks[task_id]['status'] = 'completed'
            _tasks[task_id]['progress'] = 1.0
        _save_task(task_id, _tasks[task_id])
    except Exception as exc:
        _logger.exception(f'[CNBacktest {task_id[:8]}] 失败: {exc}')
        with _lock:
            _tasks[task_id]['status'] = 'failed'
            _tasks[task_id]['error'] = str(exc) or type(exc).__name__
        try:
            _save_task(task_id, _tasks[task_id])
        except Exception:
            pass


def get_cn_backtest_status(task_id: str) -> Optional[dict]:
    _load_history_from_disk()
    t = _tasks.get(task_id)
    if t is None:
        return None
    return {
        'task_id': task_id,
        'status': t['status'],
        'progress': t['progress'],
        'error': t.get('error'),
    }


def get_cn_backtest_result(task_id: str) -> Optional[dict]:
    _load_history_from_disk()
    t = _tasks.get(task_id)
    if t is None or t['status'] != 'completed':
        return None
    return t['result']


def get_cn_backtest_history(limit: int = 30) -> list[dict]:
    _load_history_from_disk()
    items: list[dict] = []
    with _lock:
        for tid, t in _tasks.items():
            res = t.get('result') or {}
            s = res.get('summary') or {}
            p = res.get('params') or t.get('params') or {}
            items.append({
                'task_id': tid,
                'status': t['status'],
                'created_at': t['created_at'],
                'board': p.get('board'),
                'board_name': p.get('board_name'),
                'strategy': p.get('strategy'),
                'benchmark_name': s.get('benchmark_name') or p.get('benchmark_name'),
                'regime_enabled': p.get('regime_enabled', True),
                'breadth_override_pct': p.get('breadth_override_pct'),
                'force_flat_in_bear': bool(p.get('force_flat_in_bear', False)),
                'start': p.get('start'),
                'end': p.get('end'),
                'total_return': s.get('total_return'),
                'excess_return': s.get('excess_return'),
                'sharpe': s.get('sharpe'),
                'max_drawdown': s.get('max_drawdown'),
            })
    items.sort(key=lambda x: x['created_at'], reverse=True)
    return items[:limit]
