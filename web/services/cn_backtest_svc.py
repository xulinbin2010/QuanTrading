"""A 股回测异步任务服务与历史记录持久化（委托 AsyncTaskRepository）。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from core.cn_backtest import run_cn_backtest
from web.services.task_store import AsyncTaskRepository

_RESULTS_DIR = Path(__file__).resolve().parents[2] / 'data' / 'cn_backtest_results'
_repo = AsyncTaskRepository(_RESULTS_DIR, name='CNBacktest', max_workers=2, save_on_error=True)


def _run_cn_worker(task_id: str, params: dict) -> dict:
    del task_id
    return run_cn_backtest(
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
        n_entry_mode=params.get('n_entry_mode'),
        max_pullback_days=params.get('max_pullback_days'),
        shrink_vol_ratio=params.get('shrink_vol_ratio'),
        time_stop_days=params.get('time_stop_days'),
        regime_enabled=bool(params.get('regime_enabled', True)),
        bear_mode=params.get('bear_mode'),
        breadth_override_pct=params.get('breadth_override_pct'),
        force_flat_in_bear=bool(params.get('force_flat_in_bear', False)),
        daily=True,
    )


def submit_cn_backtest(params: dict) -> str:
    return _repo.submit(params, _run_cn_worker)


def get_cn_backtest_status(task_id: str) -> Optional[dict]:
    return _repo.get_status(task_id)


def get_cn_backtest_result(task_id: str) -> Optional[dict]:
    return _repo.get_result(task_id)


def get_cn_backtest_history(limit: int = 30) -> list[dict]:
    items: list[dict] = []
    for tid, t in _repo.snapshot_items():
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
            'n_entry_mode': p.get('n_entry_mode'),
            'benchmark_name': s.get('benchmark_name') or p.get('benchmark_name'),
            'regime_enabled': p.get('regime_enabled', True),
            'bear_mode': p.get('bear_mode'),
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
