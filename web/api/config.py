"""系统配置 API 路由（纯路由层，业务委托至 web.services.config_svc）。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import config as cfg
from core.database import Database
from web.services import config_svc

router = APIRouter(prefix='/api/config', tags=['config'])

# 保留可被测试 patch 的覆写点（向后兼容 tests/test_scheduler_data_backfill.py）
_db: Database | None = None


class ParamUpdate(BaseModel):
    params: list[dict]


@router.get('')
def get_config():
    """返回完整配置：策略参数 + 本地存储路径"""
    return config_svc.get_config(db=_db)


@router.put('')
def update_config(body: ParamUpdate):
    """批量更新策略参数，校验类型后写入 DB 并刷新内存"""
    try:
        return config_svc.update_config(body.params, db=_db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/reload')
def reload_config():
    """从 DB 重新加载参数到内存"""
    return config_svc.reload_config()
