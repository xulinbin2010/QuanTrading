"""美股与 A 股市场撮合制度抽象（MarketRuleSet）。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import pandas as pd

from core.cn_market import (
    calc_cn_commission,
    classify_cn_board,
    get_board_config,
    is_cn_tradable_code,
    is_limit_down_blocked,
    is_limit_up_blocked,
    round_cn_buy_shares,
)
from core.universe import is_non_tradable_symbol
from .params import us_param
from .types import PositionState


def calc_us_commission(shares: int, price: float, is_sell: bool = False) -> float:
    """IBKR 阶梯定价（Tiered，美股）：每股 $0.0035，最低 $0.35，上限 1% 成交额。"""
    if shares <= 0 or price <= 0:
        return 0.0
    trade_value = shares * price
    commission = max(0.35, shares * 0.0035)
    commission = min(commission, trade_value * 0.01)
    if is_sell:
        commission += trade_value * 0.0000278
        commission += min(shares * 0.000166, 8.30)
    return round(commission, 4)


class MarketRuleSet(ABC):
    """市场制度抽象基类。"""

    market: str = ''

    @abstractmethod
    def can_sell(
        self,
        pos: PositionState,
        cur_date: pd.Timestamp,
        df: pd.DataFrame | None,
    ) -> tuple[bool, str | None]:
        """校验今日是否可执行卖出。不可卖时返回 (False, defer_reason_tag)。"""
        ...

    @abstractmethod
    def can_buy(
        self,
        symbol: str,
        cur_date: pd.Timestamp,
        prev_date: pd.Timestamp | None,
        df: pd.DataFrame | None,
        max_entry_slippage: float,
        sleeve: str = 'main',
    ) -> tuple[bool, str | None]:
        """校验今日开盘是否可执行买入。不可买时返回 (False, skip_reason_tag)。"""
        ...

    @abstractmethod
    def calc_buy_order(
        self,
        open_p: float,
        main_open_nav: float,
        available_cash: float,
        min_cash_reserve: float,
        atr_val: float | None,
        params: dict[str, Any],
        sleeve: str = 'main',
        target_budget: float | None = None,
    ) -> tuple[int, float, float]:
        """计算可买 (shares, commission, total_cost)。无法买入时返回 (0, 0.0, 0.0)。"""
        ...

    @abstractmethod
    def calc_commission(self, shares: int, price: float, is_sell: bool = False) -> float:
        ...

    def format_entry_fill(
        self,
        open_p: float,
        close_p: float,
        shares: int,
        commission: float,
    ) -> tuple[float, float, float]:
        """返回建仓落账所需的 (avg_cost, initial_peak_price, stored_buy_commission)。"""
        return open_p, max(open_p, close_p), commission


class USMarketRules(MarketRuleSet):
    """美股制度：T+0、1 股整数、OPG 滑点保护、IBKR 阶梯佣金、严禁交易 ^VIX 等指数。"""

    market = 'us'

    def can_sell(
        self,
        pos: PositionState,
        cur_date: pd.Timestamp,
        df: pd.DataFrame | None,
    ) -> tuple[bool, str | None]:
        if df is None or cur_date not in df.index:
            return False, 'suspended'
        return True, None

    def can_buy(
        self,
        symbol: str,
        cur_date: pd.Timestamp,
        prev_date: pd.Timestamp | None,
        df: pd.DataFrame | None,
        max_entry_slippage: float,
        sleeve: str = 'main',
    ) -> tuple[bool, str | None]:
        if is_non_tradable_symbol(symbol):
            return False, 'non_tradable'
        if df is None or cur_date not in df.index:
            return False, 'no_bar'
        open_p = float(df.loc[cur_date, 'open'])
        if open_p <= 0:
            return False, 'invalid_price'
        if sleeve == 'main' and prev_date is not None and prev_date in df.index:
            prev_close = float(df.loc[prev_date, 'close'])
            if prev_close > 0 and open_p > prev_close * (1.0 + max_entry_slippage):
                return False, 'slippage'
        return True, None

    def calc_buy_order(
        self,
        open_p: float,
        main_open_nav: float,
        available_cash: float,
        min_cash_reserve: float,
        atr_val: float | None,
        params: dict[str, Any],
        sleeve: str = 'main',
        target_budget: float | None = None,
    ) -> tuple[int, float, float]:
        if open_p <= 0 or available_cash <= 0:
            return 0, 0.0, 0.0
        if sleeve == 'bullet':
            budget = min(float(target_budget or available_cash), available_cash)
            qty = int(budget // open_p)
            while qty > 0:
                comm = calc_us_commission(qty, open_p, is_sell=False)
                cost = qty * open_p + comm
                if cost <= available_cash:
                    return qty, comm, cost
                qty -= 1
            return 0, 0.0, 0.0

        pos_pct = float(us_param(params, 'position_pct'))
        target_risk_pct = float(us_param(params, 'target_risk_per_pos'))
        atr_mult = float(us_param(params, 'atr_stop_multiplier'))

        qty_by_pct = int(main_open_nav * pos_pct / open_p)
        if atr_val is not None and atr_val > 0:
            stop_dist = atr_mult * atr_val
            qty_by_risk = int((main_open_nav * target_risk_pct) / stop_dist) if stop_dist > 0 else qty_by_pct
            qty = min(qty_by_risk, qty_by_pct) if qty_by_risk > 0 else qty_by_pct
        else:
            qty = qty_by_pct

        if qty <= 0:
            return 0, 0.0, 0.0
        comm = calc_us_commission(qty, open_p, is_sell=False)
        cost = qty * open_p + comm
        if available_cash - cost < min_cash_reserve:
            return 0, 0.0, 0.0
        return qty, comm, cost

    def calc_commission(self, shares: int, price: float, is_sell: bool = False) -> float:
        return calc_us_commission(shares, price, is_sell=is_sell)

    def format_entry_fill(
        self,
        open_p: float,
        close_p: float,
        shares: int,
        commission: float,
    ) -> tuple[float, float, float]:
        del close_p, commission
        avg_cost = round(open_p, 4)
        stored_comm = self.calc_commission(shares, avg_cost, is_sell=False)
        return avg_cost, open_p, stored_comm


class CNMarketRules(MarketRuleSet):
    """A 股分板块制度：T+1 锁仓、一字涨跌停拦截/顺延、100/200 股整手、双向佣金+卖出印花税。"""

    market = 'cn'

    def __init__(
        self,
        board: str,
        comm_rate: float = 0.00025,
        min_comm: float = 5.0,
        stamp_tax: float = 0.0005,
        names: dict[str, str] | None = None,
    ):
        self.board = str(board)
        self.bcfg = get_board_config(self.board)
        self.limit_pct = float(self.bcfg['limit_pct'])
        self.comm_rate = float(comm_rate)
        self.min_comm = float(min_comm)
        self.stamp_tax = float(stamp_tax)
        self.names = names or {}

    def can_sell(
        self,
        pos: PositionState,
        cur_date: pd.Timestamp,
        df: pd.DataFrame | None,
    ) -> tuple[bool, str | None]:
        cur_str = str(cur_date.date())
        if pos.entry_date == cur_str:
            return False, 't_plus_1'
        if df is None or cur_date not in df.index:
            return False, 'suspended'
        loc = int(df.index.get_loc(cur_date))
        row = df.iloc[loc]
        prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else float(row['open'])
        if is_limit_down_blocked(
            float(row['open']), float(row['high']), float(row['low']),
            prev_close, self.limit_pct,
        ):
            return False, 'limit_down'
        return True, None

    def can_buy(
        self,
        symbol: str,
        cur_date: pd.Timestamp,
        prev_date: pd.Timestamp | None,
        df: pd.DataFrame | None,
        max_entry_slippage: float,
        sleeve: str = 'main',
    ) -> tuple[bool, str | None]:
        if classify_cn_board(symbol) != self.board:
            return False, 'wrong_board'
        if not is_cn_tradable_code(symbol, self.names.get(symbol)):
            return False, 'non_tradable'
        if df is None or cur_date not in df.index:
            return False, 'no_bar'
        loc = int(df.index.get_loc(cur_date))
        row = df.iloc[loc]
        open_p = float(row['open'])
        if open_p <= 0:
            return False, 'invalid_price'
        prev_close = float(df.iloc[loc - 1]['close']) if loc > 0 else open_p
        if is_limit_up_blocked(
            open_p, float(row['high']), float(row['low']),
            prev_close, self.limit_pct,
        ):
            return False, 'limit_up'
        if prev_close > 0 and open_p > prev_close * (1.0 + max_entry_slippage):
            return False, 'slippage'
        return True, None

    def calc_buy_order(
        self,
        open_p: float,
        main_open_nav: float,
        available_cash: float,
        min_cash_reserve: float,
        atr_val: float | None,
        params: dict[str, Any],
        sleeve: str = 'main',
        target_budget: float | None = None,
    ) -> tuple[int, float, float]:
        del atr_val, sleeve, target_budget, min_cash_reserve
        if open_p <= 0 or available_cash <= 0:
            return 0, 0.0, 0.0
        pos_pct = float(params.get('position_pct', self.bcfg['defaults']['position_pct']))
        budget = min(main_open_nav * pos_pct, available_cash * 0.995)
        qty = round_cn_buy_shares(self.board, budget, open_p)
        if qty <= 0:
            return 0, 0.0, 0.0
        comm = self.calc_commission(qty, open_p, is_sell=False)
        cost = qty * open_p + comm
        if cost > available_cash:
            qty = round_cn_buy_shares(
                self.board,
                max(0.0, available_cash - self.min_comm - 20.0),
                open_p,
            )
            if qty <= 0:
                return 0, 0.0, 0.0
            comm = self.calc_commission(qty, open_p, is_sell=False)
            cost = qty * open_p + comm
            if cost > available_cash:
                return 0, 0.0, 0.0
        return int(qty), float(comm), float(cost)

    def calc_commission(self, shares: int, price: float, is_sell: bool = False) -> float:
        return calc_cn_commission(
            shares,
            price,
            is_sell=is_sell,
            comm_rate=self.comm_rate,
            min_comm=self.min_comm,
            stamp_tax=self.stamp_tax,
        )
