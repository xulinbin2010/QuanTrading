"""策略回测 API 路由"""
from fastapi import APIRouter, HTTPException
from core.universe import normalize_us_universe
from web.models import BacktestRequest, FactorComboSaveRequest
from web.services import backtest_svc

router = APIRouter(prefix='/api/backtest', tags=['backtest'])


@router.post('/run')
def run(req: BacktestRequest):
    """提交回测任务，立即返回 task_id，后台异步执行"""
    try:
        universe = normalize_us_universe(req.universe)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    params = {
        'period':          req.period,
        'top':             req.top_n,
        'initial_cash':    req.initial_cash,
        'position_pct':    req.position_pct,
        'exit_mode':       req.exit_mode,
        'start':           req.start,
        'end':             req.end,
        'universe':        universe,
        'daily':           req.daily,
        'min_cap_b':       req.min_cap_b,
        'max_cap_b':       req.max_cap_b,
        'deny_industries': req.deny_industries,
        'factors':         req.factors,
        'factor_params':   req.factor_params,
        'pool_mode':       req.pool_mode,
        'strategy':        req.strategy,
        'strategy_id':     req.strategy_id or req.strategy,
        'plugins':         req.plugins,
        # 止损参数覆盖（None 表示使用 config 值）
        'stop_loss_pct':              req.stop_loss_pct,
        'atr_stop_multiplier':        req.atr_stop_multiplier,
        'atr_stop_floor':             req.atr_stop_floor,
        'trail_stop_activate_pct':    req.trail_stop_activate_pct,
        'trail_stop_pct':             req.trail_stop_pct,
        'trail_stop_tier1_threshold': req.trail_stop_tier1_threshold,
        'trail_stop_tier1_pct':       req.trail_stop_tier1_pct,
        'trail_stop_tier2_threshold': req.trail_stop_tier2_threshold,
        'trail_stop_tier2_pct':       req.trail_stop_tier2_pct,
        'rs_decay_enabled':           req.rs_decay_enabled,
        'rs_decay_threshold':         req.rs_decay_threshold,
        'rs_decay_min_profit':        req.rs_decay_min_profit,
        'time_stop_days':             req.time_stop_days,
        'time_stop_min_return':       req.time_stop_min_return,
    }
    task_id = backtest_svc.submit_backtest(params)
    return {'task_id': task_id}


@router.get('/status/{task_id}')
def status(task_id: str):
    s = backtest_svc.get_status(task_id)
    if s is None:
        raise HTTPException(status_code=404, detail='任务不存在')
    return s


@router.get('/result/{task_id}')
def result(task_id: str):
    r = backtest_svc.get_result(task_id)
    if r is None:
        s = backtest_svc.get_status(task_id)
        if s is None:
            raise HTTPException(status_code=404, detail='任务不存在')
        if s['status'] == 'failed':
            raise HTTPException(status_code=500, detail=s.get('error', '回测失败'))
        raise HTTPException(status_code=202, detail='回测尚未完成')
    return r


@router.get('/history')
def history():
    return backtest_svc.get_history()


@router.delete('/history/{task_id}')
def delete_history_item(task_id: str):
    ok = backtest_svc.delete_history_item(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail='历史记录不存在或任务正在运行中')
    return {'status': 'deleted', 'task_id': task_id}


@router.delete('/history')
def clear_history():
    deleted = backtest_svc.clear_history()
    return {'status': 'cleared', 'deleted': deleted}


@router.get('/combos')
def list_combos():
    """列出所有因子组合（内置预设 + 用户保存的）"""
    return backtest_svc.list_combos()


@router.post('/combos')
def save_combo(req: FactorComboSaveRequest):
    """保存当前因子选择为命名组合"""
    if not req.name.strip():
        raise HTTPException(status_code=400, detail='组合名称不能为空')
    if not req.factors:
        raise HTTPException(status_code=400, detail='至少选择一个因子')
    combo = backtest_svc.save_combo(req.name, req.factors, req.factor_params)
    return combo


@router.delete('/combos/{combo_id}')
def delete_combo(combo_id: str):
    """删除用户组合（内置组合不可删除）"""
    ok = backtest_svc.delete_combo(combo_id)
    if not ok:
        raise HTTPException(status_code=400, detail='内置组合不可删除，或组合不存在')
    return {'status': 'deleted', 'id': combo_id}
