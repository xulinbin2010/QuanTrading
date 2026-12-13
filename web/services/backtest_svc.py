"""回测服务层：异步运行 run_backtest()，委托 AsyncTaskRepository 管理有界线程池与持久化。"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Optional

from core.io_utils import atomic_write_json
from web.services.task_store import AsyncTaskRepository

_logger = logging.getLogger(__name__)
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

# 保留模块级变量供测试 patch 兼容
_tasks: dict[str, dict] = {}
_history_loaded = False
_RESULTS_DIR = os.path.join(_ROOT, 'data', 'backtest_results')
_COMBOS_FILE = os.path.join(_ROOT, 'data', 'factor_combos.json')


def _set_history_loaded(v: bool) -> None:
    global _history_loaded
    _history_loaded = v


_repo = AsyncTaskRepository(
    _RESULTS_DIR,
    name='回测',
    max_workers=2,
    save_on_error=False,
    init_event_loop=True,
    get_results_dir=lambda: _RESULTS_DIR,
    get_tasks=lambda: _tasks,
    get_loaded=lambda: _history_loaded,
    set_loaded=_set_history_loaded,
)
_lock = _repo.lock

# 内置预设：RSMomentum 5条件完整版
_BUILTIN_COMBOS: list[dict] = [
    {
        'id':           'rs_momentum_default',
        'name':         'RSMomentum 默认',
        'description':  'RS动量策略5个核心条件：相对强度+突破+放量+不崩+上升趋势',
        'builtin':      True,
        'factors':      ['rs_score', 'breakout', 'volume_surge', 'volume_divergence',
                         'trend_filter', 'drawdown_filter'],
        'factor_params': {},
    },
]


def _run_us_backtest(task_id: str, params: dict) -> dict:
    short_id = task_id[:8]
    _logger.info('[回测 %s] 开始 params=%s', short_id, params)
    from core.us_backtest import run_backtest

    exclude = {'strategy', 'hard_stop', 'pos_pct', 'ema_stop'}
    rs_params = {k: v for k, v in params.items() if k not in exclude}
    rs_params['pool_mode'] = 'strict'
    rs_params['auto_update'] = False
    result = run_backtest(**{**rs_params, 'daily': True})

    daily = result.get('daily_holdings') or []
    if daily:
        _logger.info('[回测 %s] 每日持仓明细（共 %d 天）:', short_id, len(daily))
        for snap in daily:
            holdings = snap.get('holdings') or []
            syms = ' '.join(h['symbol'] for h in holdings) if holdings else '空仓'
            _logger.info(
                '  %s  持仓%d只  净值$%10,.0f  [%s]',
                snap['date'], len(holdings), snap.get('equity', 0), syms,
            )

    s = result.get('summary', {})
    _logger.info(
        '[回测 %s] 完成  收益%.1f%%  Sharpe=%.2f  交易%d次',
        short_id, s.get('total_return', 0) * 100, s.get('sharpe', 0), s.get('total_trades', 0),
    )
    return result


def submit_backtest(params: dict) -> str:
    return _repo.submit(params, _run_us_backtest)


def get_status(task_id: str) -> Optional[dict]:
    return _repo.get_status(task_id)


def get_result(task_id: str) -> Optional[dict]:
    res = _repo.get_result(task_id)
    if not isinstance(res, dict):
        return res
    summary = res.get('summary') or {}
    bt_start = summary.get('bt_start')
    curve = res.get('equity_curve') or []
    needs_trim = bool(bt_start and curve and str(curve[0].get('date', '')) < str(bt_start))
    needs_breakdown = 'period_breakdown' not in res
    if needs_trim or needs_breakdown:
        from core.us_backtest import compute_period_breakdown
        out = dict(res)
        if needs_trim:
            curve = [p for p in curve if str(p.get('date', '')) >= str(bt_start)]
            out['equity_curve'] = curve
        if needs_breakdown:
            out['period_breakdown'] = compute_period_breakdown(
                curve,
                out.get('trades') or [],
                initial_cash=summary.get('initial_cash'),
                bt_start=bt_start,
            )
        return out
    return res


def delete_history_item(task_id: str) -> bool:
    """删除单条回测历史记录（内存 + 磁盘 JSON）；运行中的任务不允许删除。"""
    return _repo.delete_item(task_id)


def clear_history() -> int:
    """清空所有已完成/失败的历史回测记录（保护运行中任务）。"""
    return _repo.clear_finished()


def get_history() -> list[dict]:
    items = []
    for tid, task in _repo.snapshot_items():
        res = task.get('result') or {}
        summary = res.get('summary', {}) if isinstance(res, dict) else {}
        p = task.get('params') or {}
        factors = p.get('factors') or []
        trades = res.get('trades', []) if isinstance(res, dict) else []
        days_list = [t['days_held'] for t in trades if isinstance(t.get('days_held'), (int, float))]
        avg_days = round(sum(days_list) / len(days_list), 1) if days_list else summary.get('avg_hold_days')
        plugs = p.get('plugins') or {}
        bullet_enabled = bool(summary.get('bullet_enabled', (plugs.get('panic_bullet') or {}).get('enabled', False)))
        exit_mode = summary.get('exit_mode') or p.get('exit_mode') or 'legacy'
        items.append({
            'task_id':        tid,
            'status':         task['status'],
            'created_at':     task['created_at'],
            'universe':       summary.get('universe', p.get('universe', 'sp500+ndx')),
            'factors':        factors,
            'exit_mode':      exit_mode,
            'bullet_enabled': bullet_enabled,
            'top_n':          p.get('top'),
            'total_return':   summary.get('total_return'),
            'excess_return':  summary.get('excess_return'),
            'max_drawdown':   summary.get('max_drawdown'),
            'sharpe':         summary.get('sharpe'),
            'total_trades':   summary.get('total_trades'),
            'bt_start':       summary.get('bt_start'),
            'bt_end':         summary.get('bt_end'),
            'avg_days':       avg_days,
        })
    items.sort(key=lambda x: x['created_at'], reverse=True)
    return items


# ── 因子组合 CRUD ──────────────────────────────────────────────

def _load_user_combos() -> list[dict]:
    if not os.path.exists(_COMBOS_FILE):
        return []
    try:
        with open(_COMBOS_FILE, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return []


def _save_user_combos(combos: list[dict]) -> None:
    atomic_write_json(_COMBOS_FILE, combos, indent=2)


def list_combos() -> list[dict]:
    """返回内置预设 + 用户保存的组合。"""
    return _BUILTIN_COMBOS + _load_user_combos()


def save_combo(name: str, factors: list[str], factor_params: dict | None = None) -> dict:
    """保存新因子组合，返回含 id 的完整 combo dict。"""
    combo = {
        'id':            str(uuid.uuid4()),
        'name':          name.strip(),
        'builtin':       False,
        'factors':       factors,
        'factor_params': factor_params or {},
        'created_at':    time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    combos = _load_user_combos()
    combos.append(combo)
    _save_user_combos(combos)
    return combo


def delete_combo(combo_id: str) -> bool:
    """删除用户组合（内置组合不可删除）。返回是否删除成功。"""
    if any(c['id'] == combo_id for c in _BUILTIN_COMBOS):
        return False
    combos = _load_user_combos()
    new_combos = [c for c in combos if c['id'] != combo_id]
    if len(new_combos) == len(combos):
        return False
    _save_user_combos(new_combos)
    return True
