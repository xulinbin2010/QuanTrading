"""统一量化引擎的核心不可变/可序列化数据结构（零 Web/DB 依赖）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class PositionState:
    symbol: str
    sleeve: str = 'main'  # 'main' | 'bullet'
    name: str = ''
    shares: int = 0
    avg_cost: float = 0.0
    buy_commission: float = 0.0
    entry_date: str = ''
    peak_price: float = 0.0
    last_close: float = 0.0
    atr_at_entry: float | None = None
    pool_name: str | None = None
    sector: str | None = None
    industry: str | None = None
    pending_exit_reason: str | None = None


@dataclass
class BulletState:
    enabled: bool = False
    reserve_pct: float = 0.10
    cash: float = 0.0
    frozen_budget: float = 0.0
    tranches_used: int = 0
    last_buy_date: str | None = None
    entry_date: str | None = None
    realized_pnl: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            'enabled': bool(self.enabled),
            'reserve_pct': float(self.reserve_pct),
            'cash': round(float(self.cash), 4),
            'frozen_budget': round(float(self.frozen_budget), 4),
            'tranches_used': int(self.tranches_used),
            'last_buy_date': self.last_buy_date,
            'entry_date': self.entry_date,
            'realized_pnl': round(float(self.realized_pnl), 2),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, *, enabled: bool = False, reserve_pct: float = 0.10, cash: float = 0.0) -> BulletState:
        d = data or {}
        return cls(
            enabled=bool(d.get('enabled', enabled)),
            reserve_pct=float(d.get('reserve_pct', reserve_pct)),
            cash=float(d.get('cash', cash)),
            frozen_budget=float(d.get('frozen_budget', 0.0) or 0.0),
            tranches_used=int(d.get('tranches_used', 0) or 0),
            last_buy_date=d.get('last_buy_date') or None,
            entry_date=d.get('entry_date') or None,
            realized_pnl=float(d.get('realized_pnl', 0.0) or 0.0),
        )


@dataclass
class OrderIntent:
    symbol: str
    side: str               # 'BUY' | 'SELL'
    sleeve: str = 'main'    # 'main' | 'bullet'
    score: float = 0.0
    reason: str = ''
    target_budget: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RegimeDecision:
    state: str = 'neutral'  # 'bull' | 'neutral' | 'bear'
    score: float = 0.0
    allow_new: bool = True
    eff_max_pos: int = 4
    eff_trail_activate: float = 0.12
    eff_trail_pct: float = -0.06
    force_flat: bool = False
    max_rs_percentile: float | None = None  # 例如 0.05 表示仅允许全池 RS 前 5%
    brake_flags: dict[str, bool] = field(default_factory=dict)
    block_reason: str | None = None


@dataclass
class PortfolioState:
    cash: float
    positions: dict[tuple[str, str], PositionState] = field(default_factory=dict)
    pending_buys: list[OrderIntent] = field(default_factory=list)
    bullet: BulletState = field(default_factory=BulletState)
    eval_day_counter: int = 0
    realized_pnl: float = 0.0

    def main_positions(self) -> dict[str, PositionState]:
        return {sym: pos for (sym, slv), pos in self.positions.items() if slv == 'main'}

    def bullet_positions(self) -> dict[str, PositionState]:
        return {sym: pos for (sym, slv), pos in self.positions.items() if slv == 'bullet'}


@dataclass
class TradeFill:
    trade_date: str
    symbol: str
    name: str
    sleeve: str
    action: str             # 'BUY' | 'SELL'
    shares: int
    price: float
    commission: float
    pnl: float | None = None
    ret: float | None = None
    reason: str = ''
    entry_date: str | None = None
    entry_price: float | None = None
    days_held: int | None = None
    pool_name: str | None = None


@dataclass
class DailySnapshot:
    snapshot_date: str
    net_liquidation: float
    cash: float
    market_value: float
    bullet_cash: float
    bullet_market_value: float
    unrealized_pnl: float
    realized_pnl: float
    bullet_realized_pnl: float
    bench_close: float | None
    regime_state: str
    positions_count: int
    holdings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class DayResult:
    trade_date: str
    fills: list[TradeFill]
    snapshot: DailySnapshot
    limit_up_skipped: int = 0
    limit_down_deferred: int = 0
    suspended_deferred: int = 0
    spy_brake: bool = False
    vix_brake: bool = False
    breadth_weak: bool = False
    regime_state: str = 'neutral'
    bullet_buy_count: int = 0
    bullet_sell_count: int = 0


@dataclass
class EngineRunResult:
    final_state: PortfolioState
    fills: list[TradeFill]
    snapshots: list[DailySnapshot]
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketContext:
    """同市场（及同板块/池）可复用的预加载行情与指标上下文。"""
    market: str                     # 'us' | 'cn'
    universe: str
    bench_symbol: str
    bench_name: str
    bench_df: pd.DataFrame
    bench_close: pd.Series
    all_dates: pd.DatetimeIndex
    stock_data: dict[str, pd.DataFrame]
    tradable_pool: dict[str, pd.DataFrame]
    atr_series: dict[str, pd.Series]
    ema21_series: dict[str, pd.Series]
    vix_close: pd.Series
    breadth_series: pd.Series
    mss_series: pd.Series
    spy_rolling_ret: pd.Series
    spy_252d_dd: pd.Series
    cn_regime_df: pd.DataFrame | None
    names: dict[str, str]
    sector_map: dict[str, str]
    industry_map: dict[str, str | None]
    info_map: dict[str, dict[str, Any]]
    board_cfg: dict[str, Any] | None = None
