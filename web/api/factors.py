"""因子看板 API 路由"""
from __future__ import annotations
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from web.services import data_sync_svc, factor_svc
from core.universe import US_CORE_UNIVERSE, get_tickers, normalize_us_universe

router = APIRouter(prefix='/api/factors', tags=['factors'])


class SyncRequest(BaseModel):
    universe: str = US_CORE_UNIVERSE
    refresh_constituents: bool = False
    force_refresh_recent_days: int = 0


@router.get('/tickers')
def tickers(universe: str = Query(US_CORE_UNIVERSE)):
    try:
        return get_tickers(universe)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/registry')
def factor_registry():
    """返回所有注册因子的元数据 + 当前启用状态"""
    try:
        return factor_svc.get_factor_registry()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/scan')
def scan(
    universe: str = Query(US_CORE_UNIVERSE),
    top: int = Query(100, ge=0, le=3000),
    force: bool = Query(False),
):
    """全股票池因子扫描（纯本地 Parquet + 交易日版本缓存）"""
    try:
        return factor_svc.scan_factors(universe=normalize_us_universe(universe), top=top, force=force)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/freshness')
def freshness(universe: str = Query(US_CORE_UNIVERSE)):
    """纯本地检查股票池行情新鲜度与美股交易时段"""
    try:
        return data_sync_svc.get_data_freshness(universe=normalize_us_universe(universe))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/sync')
def start_sync(req: SyncRequest):
    """启动分批增量补数任务"""
    try:
        return data_sync_svc.start_sync(
            universe=normalize_us_universe(req.universe),
            refresh_constituents=req.refresh_constituents,
            force_refresh_recent_days=req.force_refresh_recent_days,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/sync/status')
def sync_status():
    """查询补数任务进度"""
    return data_sync_svc.get_sync_status()


@router.post('/sync/cancel')
def cancel_sync():
    """请求取消当前补数任务"""
    return data_sync_svc.cancel_sync()


@router.get('/stock/{symbol}')
def stock_detail(
    symbol: str,
    days: int = Query(120, le=500),
    years: int | None = Query(None, ge=1, le=2),
):
    """单股因子详情"""
    try:
        return factor_svc.get_stock_factors(symbol=symbol.upper(), days=days, years=years)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/stock/{symbol}/news')
def stock_news(symbol: str):
    """单股新闻 & SEC 公告（8-K/10-K/10-Q），按需加载，2 小时缓存"""
    try:
        from core.stock_news import get_stock_news
        return get_stock_news(symbol.upper())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get('/earnings')
def earnings(symbols: str = Query(..., description='逗号分隔的股票代码，如 AAPL,NVDA')):
    """批量查询下次财报日期（缓存 12 小时）"""
    try:
        from core.earnings import prefetch_earnings
        sym_list = [s.strip().upper() for s in symbols.split(',') if s.strip()]
        result = prefetch_earnings(sym_list)
        return {k: (v.isoformat() if v else None) for k, v in result.items()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete('/cache')
def clear_cache(universe: str = Query(None)):
    """手动清除因子缓存"""
    try:
        factor_svc.invalidate_cache(universe)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'status': 'ok'}
