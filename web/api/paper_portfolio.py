"""本地模拟盘（Paper Portfolio）API 路由，零券商依赖。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from web.services import paper_portfolio_svc

router = APIRouter(prefix='/api/paper', tags=['paper-portfolio'])


class PaperResetRequest(BaseModel):
    strategy: str = 'rs_momentum'
    initial_cash: float = 60000.0
    start_date: Optional[str] = None
    pool_mode: str = 'strict'
    universe: str = 'sp500+ndx'
    top_n: int = 4
    rebalance_days: int = 5
    auto_backfill: bool = True
    auto_update: bool = True


class PaperStepRequest(BaseModel):
    auto_update: bool = True


@router.get('/summary')
def summary(include_preview: bool = Query(True)):
    try:
        return paper_portfolio_svc.get_summary(include_preview=include_preview)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/status')
def status():
    return paper_portfolio_svc.get_run_status()


@router.get('/equity')
def equity(limit: int = Query(500, ge=1, le=5000)):
    try:
        return paper_portfolio_svc.get_equity_curve(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/trades')
def trades(symbol: Optional[str] = Query(None), limit: int = Query(200, ge=1, le=1000)):
    try:
        return paper_portfolio_svc.get_trades(symbol=symbol, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/step')
def step(req: PaperStepRequest = PaperStepRequest()):
    try:
        res = paper_portfolio_svc.step_to_latest(auto_update=req.auto_update)
        return {'step': res, 'summary': paper_portfolio_svc.get_summary()}
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/reset')
def reset(req: PaperResetRequest):
    try:
        res = paper_portfolio_svc.reset_portfolio(
            strategy=req.strategy,
            initial_cash=req.initial_cash,
            start_date=req.start_date,
            pool_mode=req.pool_mode,
            universe=req.universe,
            top_n=req.top_n,
            rebalance_days=req.rebalance_days,
            auto_backfill=req.auto_backfill,
            auto_update=req.auto_update,
        )
        return {**res, 'summary': paper_portfolio_svc.get_summary()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
