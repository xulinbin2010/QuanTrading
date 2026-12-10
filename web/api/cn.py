"""A 股分板块量化（选股扫描 + 策略回测 + 数据同步）API 路由。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from core.cn_universe import list_all_boards_summary
from web.services import cn_backtest_svc, cn_paper_portfolio_svc, cn_scan_svc, cn_sync_svc

router = APIRouter(prefix='/api/cn', tags=['cn-quant'])


class CNSyncRequest(BaseModel):
    board: str = 'main'
    refresh_constituents: bool = False


class CNBacktestRequest(BaseModel):
    board: str = 'main'
    strategy: str = 'cn_rs_momentum'
    period: str = '1y'
    start: Optional[str] = None
    end: Optional[str] = None
    initial_cash: float = 500_000.0
    max_positions: Optional[int] = None
    position_pct: Optional[float] = None
    stop_loss_pct: Optional[float] = None
    atr_stop_multiplier: Optional[float] = None
    trail_activate_pct: Optional[float] = None
    trail_stop_pct: Optional[float] = None
    rs_period: Optional[int] = None
    rebalance_days: Optional[int] = None
    rotation_top_n: Optional[int] = None
    regime_enabled: bool = True
    breadth_override_pct: Optional[float] = None
    force_flat_in_bear: bool = False


@router.get('/boards')
def boards():
    return {'boards': list_all_boards_summary()}


@router.get('/freshness')
def freshness(board: str = Query('main')):
    try:
        return cn_sync_svc.get_cn_freshness(board=board)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/sync')
def start_sync(req: CNSyncRequest):
    try:
        return cn_sync_svc.start_cn_sync(
            board=req.board,
            refresh_constituents=req.refresh_constituents,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/sync/status')
def sync_status():
    return cn_sync_svc.get_cn_sync_status()


@router.post('/sync/cancel')
def cancel_sync():
    return cn_sync_svc.cancel_cn_sync()


@router.get('/scan')
def scan(
    board: str = Query('main'),
    top: int = Query(0, ge=0, le=3000),
    force: bool = Query(False),
):
    try:
        return cn_scan_svc.scan_cn_board(board=board, top=top, force=force)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/stock/{code}')
def stock_detail(
    code: str,
    days: int = Query(120, le=500),
    years: Optional[int] = Query(None, ge=1, le=2),
):
    try:
        return cn_scan_svc.get_cn_stock_detail(code=code, days=days, years=years)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/backtest/run')
def run_backtest(req: CNBacktestRequest):
    try:
        from core.cn_backtest import VALID_CN_STRATEGIES
        from core.cn_market import get_board_config

        get_board_config(req.board)
        if req.strategy not in VALID_CN_STRATEGIES:
            raise ValueError(f'未知 A 股策略: {req.strategy}')
        if req.breadth_override_pct is not None and not (0.1 <= req.breadth_override_pct <= 0.95):
            raise ValueError('结构性宽度门槛需在 10% ~ 95% 之间')
        task_id = cn_backtest_svc.submit_cn_backtest(req.model_dump())
        return {'task_id': task_id}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/backtest/status/{task_id}')
def backtest_status(task_id: str):
    s = cn_backtest_svc.get_cn_backtest_status(task_id)
    if s is None:
        raise HTTPException(status_code=404, detail='回测任务不存在')
    return s


@router.get('/backtest/result/{task_id}')
def backtest_result(task_id: str):
    r = cn_backtest_svc.get_cn_backtest_result(task_id)
    if r is None:
        s = cn_backtest_svc.get_cn_backtest_status(task_id)
        if s is None:
            raise HTTPException(status_code=404, detail='回测任务不存在')
        if s['status'] == 'failed':
            raise HTTPException(status_code=500, detail=s.get('error', '回测失败'))
        raise HTTPException(status_code=202, detail='回测尚未完成')
    return r


@router.get('/backtest/history')
def backtest_history(limit: int = Query(30, ge=1, le=100)):
    return {'items': cn_backtest_svc.get_cn_backtest_history(limit=limit)}


# ── A 股本地模拟盘（当前持仓） ─────────────────────────────────

class CNPaperResetRequest(BaseModel):
    board: str = 'main'
    strategy: str = 'cn_rs_momentum'
    initial_cash: float = 50000.0
    max_positions: int = 4
    position_pct: float = 0.25
    rebalance_days: int = 10
    rotation_top_n: Optional[int] = None
    regime_enabled: bool = True
    force_flat_in_bear: bool = False
    start_date: Optional[str] = None
    auto_backfill: bool = True


@router.get('/paper/summary')
def cn_paper_summary(include_preview: bool = Query(True)):
    try:
        return cn_paper_portfolio_svc.get_summary(include_preview=include_preview)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/paper/status')
def cn_paper_status():
    return cn_paper_portfolio_svc.get_run_status()


@router.get('/paper/equity')
def cn_paper_equity(limit: int = Query(500, ge=1, le=5000)):
    try:
        return cn_paper_portfolio_svc.get_equity_curve(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/paper/trades')
def cn_paper_trades(symbol: Optional[str] = Query(None), limit: int = Query(200, ge=1, le=1000)):
    try:
        return cn_paper_portfolio_svc.get_trades(symbol=symbol, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/paper/step')
def cn_paper_step():
    try:
        step_res = cn_paper_portfolio_svc.step_to_latest(auto_update=False)
        return {'step': step_res, 'summary': cn_paper_portfolio_svc.get_summary(include_preview=True)}
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/paper/reset')
def cn_paper_reset(req: CNPaperResetRequest):
    try:
        res = cn_paper_portfolio_svc.reset_portfolio(
            board=req.board,
            strategy=req.strategy,
            initial_cash=req.initial_cash,
            max_positions=req.max_positions,
            position_pct=req.position_pct,
            rebalance_days=req.rebalance_days,
            rotation_top_n=req.rotation_top_n,
            regime_enabled=req.regime_enabled,
            force_flat_in_bear=req.force_flat_in_bear,
            start_date=req.start_date,
            auto_backfill=req.auto_backfill,
        )
        return {**res, 'summary': cn_paper_portfolio_svc.get_summary(include_preview=True)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
