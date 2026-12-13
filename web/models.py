"""Pydantic 请求模型（仅保留现网路由实际使用的契约模型）。"""
from __future__ import annotations

from typing import Optional
from pydantic import BaseModel


class BacktestRequest(BaseModel):
    period: Optional[str] = '1y'
    start: Optional[str] = None
    end: Optional[str] = None
    universe: str = 'sp500+ndx'
    top_n: int = 8
    initial_cash: Optional[float] = None
    position_pct: Optional[float] = None
    exit_mode: str = 'legacy'          # legacy=多层风控止损 / simple=精简 EMA21 止损
    min_cap_b: Optional[float] = None
    max_cap_b: Optional[float] = None
    deny_industries: Optional[list[str]] = None
    daily: bool = False
    factors: Optional[list[str]] = None
    factor_params: Optional[dict] = None
    pool_mode: str = 'strict'          # 统一客观严格单路
    strategy: str = 'rs_momentum'      # 策略 ID
    strategy_id: Optional[str] = None
    plugins: Optional[dict] = None
    # RS动量策略止损参数覆盖（None = 使用 config DB 值，不影响实盘）
    stop_loss_pct:              Optional[float] = None
    atr_stop_multiplier:        Optional[float] = None
    atr_stop_floor:             Optional[float] = None
    trail_stop_activate_pct:    Optional[float] = None
    trail_stop_pct:             Optional[float] = None
    trail_stop_tier1_threshold: Optional[float] = None
    trail_stop_tier1_pct:       Optional[float] = None
    trail_stop_tier2_threshold: Optional[float] = None
    trail_stop_tier2_pct:       Optional[float] = None
    rs_decay_enabled:           Optional[bool]  = None
    rs_decay_threshold:         Optional[float] = None
    rs_decay_min_profit:        Optional[float] = None
    time_stop_days:             Optional[int]   = None
    time_stop_min_return:       Optional[float] = None


class FactorComboSaveRequest(BaseModel):
    name: str
    factors: list[str]
    factor_params: Optional[dict] = None
