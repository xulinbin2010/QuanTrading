"""收益对比 API"""
from datetime import date
from fastapi import APIRouter, Query, HTTPException
from core.universe import is_non_tradable_symbol

router = APIRouter(prefix='/api/compare', tags=['compare'])


@router.get('')
def compare_returns(
    symbols: str = Query(..., description='逗号分隔的股票代码，如 NVDA,MSFT,SPY'),
    start: str = Query(..., description='开始日期，如 2023-01-01'),
    end: str | None = Query(None, description='结束日期，默认今天'),
):
    sym_list = [s.strip().upper() for s in symbols.split(',') if s.strip()]
    if not sym_list:
        raise HTTPException(status_code=400, detail='symbols 不能为空')
    if len(sym_list) > 8:
        raise HTTPException(status_code=400, detail='最多支持 8 只标的')
    bad_syms = [s for s in sym_list if is_non_tradable_symbol(s)]
    if bad_syms:
        raise HTTPException(status_code=400, detail=f'不支持非交易指数参与收益对比: {", ".join(bad_syms)}')
    try:
        date.fromisoformat(start)
        if end:
            date.fromisoformat(end)
    except ValueError:
        raise HTTPException(status_code=400, detail='日期格式必须为 YYYY-MM-DD')

    from web.services.comparison_svc import get_comparison
    try:
        return get_comparison(sym_list, start, end)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
