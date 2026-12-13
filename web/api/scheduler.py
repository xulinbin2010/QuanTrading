"""任务调度 API 路由"""
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from web.services.scheduler_svc import get_scheduler, preview_cron

router = APIRouter(prefix='/api/scheduler', tags=['scheduler'])


class TaskUpsert(BaseModel):
    task_id: str
    name: str
    command: str
    cron_expr: str
    enabled: bool = True
    market: str | None = None


@router.get('/tasks')
def list_tasks(market: str | None = Query(None)):
    try:
        return get_scheduler().get_tasks(market=market)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"调度器获取任务失败：{e}")


@router.post('/tasks')
def upsert_task(body: TaskUpsert):
    try:
        return get_scheduler().upsert_task(
            task_id=body.task_id,
            name=body.name,
            command=body.command,
            cron_expr=body.cron_expr,
            enabled=body.enabled,
            market=body.market,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete('/tasks/{task_id}')
def delete_task(task_id: str):
    get_scheduler().delete_task(task_id)
    return {'status': 'ok'}


@router.post('/tasks/{task_id}/run-now')
def run_now(task_id: str):
    try:
        return get_scheduler().run_now(task_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post('/tasks/{task_id}/cancel')
def cancel_task(task_id: str):
    return get_scheduler().cancel_task(task_id)


@router.get('/data-status')
def data_status(market: str | None = Query(None)):
    """纯本地秒级汇总行情新鲜度及数据任务运行状态（支持 market=us|cn 按需隔离查询）。"""
    try:
        return get_scheduler().get_data_status(market=market)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取行情状态汇总失败：{e}")


@router.get('/runs')
def get_runs(task_id: str = Query(None), limit: int = Query(50, le=200), market: str | None = Query(None)):
    try:
        return get_scheduler().get_runs(task_id=task_id, limit=limit, market=market)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete('/runs/{run_id}')
def delete_run(run_id: int):
    get_scheduler().delete_run(run_id)
    return {'status': 'ok'}


@router.get('/runs/{run_id}/log')
def get_log(run_id: int):
    log = get_scheduler().get_run_log(run_id)
    return {'run_id': run_id, 'log': log}


@router.get('/cron-preview')
def cron_preview(expr: str = Query(...), count: int = Query(5, le=10),
                 tz: str = Query('Asia/Shanghai')):
    """返回 cron 表达式未来 N 次执行时间（按 tz 解析，统一换算成北京时间显示）。"""
    return preview_cron(expr=expr, count=count, tz=tz)
