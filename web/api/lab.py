"""策略实验室 API 路由（/api/lab/*）。"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from web.services import lab_svc

router = APIRouter(prefix='/api/lab', tags=['strategy-lab'])


class LabCreateRequest(BaseModel):
    name: str
    market: str = 'us'
    strategy_id: str = 'rs_momentum'
    universe: str = 'sp500+ndx'
    initial_cash: float = 60000.0
    start_date: Optional[str] = None
    params_override: Optional[dict[str, Any]] = None
    plugins: Optional[dict[str, Any]] = None
    is_primary: bool = False


class LabCloneRequest(BaseModel):
    name: Optional[str] = None
    start_date: Optional[str] = None
    initial_cash: Optional[float] = None
    params_override: Optional[dict[str, Any]] = None
    plugins_override: Optional[dict[str, Any]] = None


class LabStatusRequest(BaseModel):
    status: str  # running / paused / archived


class LabStepAllRequest(BaseModel):
    market: Optional[str] = None  # 'us' | 'cn' | None(all)


@router.get('/strategies')
def list_strategies_meta(market: Optional[str] = Query(None)):
    try:
        return lab_svc.list_strategies_meta(market=market)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/status')
def lab_run_status():
    return lab_svc.get_run_status()


@router.get('/portfolios')
def list_portfolios(
    market: Optional[str] = Query(None),
    include_archived: bool = Query(True),
):
    try:
        items = lab_svc.list_portfolios(market=market, include_archived=include_archived)
        return {'items': items}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post('/portfolios')
def create_portfolio(req: LabCreateRequest):
    try:
        res = lab_svc.create_portfolio(
            name=req.name,
            market=req.market,
            strategy_id=req.strategy_id,
            universe=req.universe,
            initial_cash=req.initial_cash,
            start_date=req.start_date,
            params_override=req.params_override,
            plugins=req.plugins,
            is_primary=req.is_primary,
        )
        detail = lab_svc.get_portfolio_detail(int(res['portfolio']['id']), include_preview=True)
        return {**res, 'detail': detail}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post('/portfolios/step-all')
def step_all_portfolios(req: LabStepAllRequest | None = None):
    try:
        mkt = req.market if req else None
        return lab_svc.step_all_running(market=mkt, auto_update=False)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/portfolios/{portfolio_id}')
def get_portfolio_detail(portfolio_id: int, include_preview: bool = Query(True)):
    try:
        return lab_svc.get_portfolio_detail(portfolio_id, include_preview=include_preview)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/portfolios/{portfolio_id}/playbook')
def get_portfolio_playbook(portfolio_id: int):
    try:
        return lab_svc.get_portfolio_playbook(portfolio_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/earnings-alerts')
def get_earnings_alerts(symbols: str = Query(..., description='逗号分隔的美股代码，如 AAPL,NVDA')):
    try:
        sym_list = [s.strip().upper() for s in symbols.split(',') if s.strip()]
        return lab_svc.get_earnings_alerts(sym_list)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/portfolios/{portfolio_id}/equity')
def get_portfolio_equity(portfolio_id: int, limit: int = Query(1000, ge=1, le=5000)):
    try:
        return lab_svc.get_equity_curve(portfolio_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get('/portfolios/{portfolio_id}/trades')
def get_portfolio_trades(
    portfolio_id: int,
    sleeve: Optional[str] = Query(None),
    is_warmup: Optional[int] = Query(None),
    limit: int = Query(300, ge=1, le=2000),
):
    try:
        return lab_svc.get_trades(portfolio_id, sleeve=sleeve, is_warmup=is_warmup, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post('/portfolios/{portfolio_id}/step')
def step_portfolio(portfolio_id: int):
    try:
        step_res = lab_svc.step_portfolio(portfolio_id, auto_update=False)
        detail = lab_svc.get_portfolio_detail(portfolio_id, include_preview=True)
        return {'step': step_res, 'detail': detail}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post('/portfolios/{portfolio_id}/clone')
def clone_portfolio(portfolio_id: int, req: LabCloneRequest):
    try:
        res = lab_svc.clone_portfolio(
            portfolio_id,
            name=req.name,
            start_date=req.start_date,
            initial_cash=req.initial_cash,
            params_override=req.params_override,
            plugins_override=req.plugins_override,
        )
        detail = lab_svc.get_portfolio_detail(int(res['portfolio']['id']), include_preview=True)
        return {**res, 'detail': detail}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.patch('/portfolios/{portfolio_id}/status')
def update_portfolio_status(portfolio_id: int, req: LabStatusRequest):
    try:
        return lab_svc.update_status(portfolio_id, req.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post('/portfolios/{portfolio_id}/primary')
def set_primary_portfolio(portfolio_id: int):
    try:
        return lab_svc.set_primary(portfolio_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete('/portfolios/{portfolio_id}')
def delete_portfolio(portfolio_id: int):
    try:
        lab_svc.delete_portfolio(portfolio_id)
        return {'status': 'deleted', 'id': portfolio_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
