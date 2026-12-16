"""统一量化引擎的可插拔插件协议与内置实现（策略 / 市场温度 / 出场 / 恐慌子弹）。"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import pandas as pd

from core.cn_regime import effective_regime_limits
from core.universe import is_non_tradable_symbol
from strategies.cn_n_wave import CNNWaveStrategy
from strategies.cn_rotation import compute_rotation_scores
from strategies.cn_rs_momentum import CNRsMomentumStrategy
from strategies.dynamic_factor import DynamicFactorStrategy
from strategies.rs_momentum import RSMomentum
from .market_rules import CNMarketRules, MarketRuleSet, USMarketRules
from .params import us_param
from .types import (
    MarketContext,
    OrderIntent,
    PortfolioState,
    PositionState,
    RegimeDecision,
)


def _clean_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _trading_days_between(all_dates: pd.DatetimeIndex, start_str: str | None, end_ts: pd.Timestamp) -> int:
    if not start_str:
        return 0
    s_ts = pd.Timestamp(start_str)
    mask = (all_dates > s_ts) & (all_dates <= end_ts)
    return int(mask.sum())


# ══════════════════════════════════════════════════════════════════
#  插件抽象接口
# ══════════════════════════════════════════════════════════════════


class StrategyPlugin(ABC):
    """选股与信号插件（仅读取 <= eval_date 数据，禁止前瞻）。"""

    id: str = ''
    name: str = ''
    market: str = ''
    description: str = ''
    default_params: dict[str, Any] = {}
    param_schema: list[dict[str, Any]] = []

    def prepare(self, ctx: MarketContext, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    def adjust_regime(
        self,
        regime: RegimeDecision,
        params: dict[str, Any],
        state: PortfolioState | None = None,
    ) -> RegimeDecision:
        del params, state
        return regime

    @abstractmethod
    def select_buys(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        selling_syms: set[str] | None = None,
    ) -> list[OrderIntent]:
        ...

    def extra_sells(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
    ) -> dict[str, str]:
        return {}


class RegimePlugin(ABC):
    """市场温度与大盘熔断插件。"""

    id: str = ''
    name: str = ''

    @abstractmethod
    def evaluate(
        self,
        eval_date: pd.Timestamp,
        ctx: MarketContext,
        params: dict[str, Any],
    ) -> RegimeDecision:
        ...


class ExitPlugin(ABC):
    """主仓止损/止盈出场插件（仅作用于 sleeve='main' 持仓）。"""

    id: str = ''
    name: str = ''

    @abstractmethod
    def check_exits(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        strategy_extra_sells: dict[str, str],
    ) -> dict[str, str]:
        ...

    def estimate_position_stop(
        self,
        pos: PositionState,
        reg_state: str,
        eff_trail_pct: float,
        params: dict[str, Any],
    ) -> tuple[float | None, str]:
        """估算当前持仓的有效止损/止盈触发价及规则标签（供详情页与盘前清单共享）。"""
        del pos, reg_state, eff_trail_pct, params
        return None, '-'

    def estimate_initial_stop(
        self,
        ref_price: float,
        atr_val: float | None,
        params: dict[str, Any],
    ) -> tuple[float | None, float | None, str]:
        """估算新开仓预设初始止损价、止损幅度与规则标签。"""
        del ref_price, atr_val, params
        return None, None, '-'


class ReservePlugin(ABC):
    """独立资金子账户（如恐慌子弹池）插件协议。"""

    id: str = ''
    name: str = ''

    @abstractmethod
    def rebalance_idle(self, state: PortfolioState, total_nav: float, params: dict[str, Any]) -> None:
        ...

    @abstractmethod
    def evaluate(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        ctx: MarketContext,
        params: dict[str, Any],
    ) -> list[OrderIntent]:
        ...


# ══════════════════════════════════════════════════════════════════
#  美股插件实现
# ══════════════════════════════════════════════════════════════════


def _is_us_symbol_allowed(sym: str, info_map: dict[str, dict], params: dict[str, Any]) -> bool:
    if is_non_tradable_symbol(sym):
        return False
    info = info_map.get(sym, {})
    cap = info.get('market_cap_b')
    ind = (info.get('industry') or '').lower()
    min_cap = params.get('min_cap_b')
    max_cap = params.get('max_cap_b')
    if cap is not None:
        if min_cap is not None and float(cap) < float(min_cap):
            return False
        if max_cap is not None and float(cap) > float(max_cap):
            return False
    deny = params.get('deny_industries') or []
    deny_set = {str(d).lower() for d in deny if d}
    if deny_set and any(d in ind for d in deny_set):
        return False
    if bool(us_param(params, 'fund_filter_enabled')):
        roe = info.get('roe')
        de = info.get('debt_to_equity')
        rev = info.get('revenue_growth')
        min_roe = us_param(params, 'fund_min_roe')
        max_de = us_param(params, 'fund_max_de')
        min_rev = us_param(params, 'fund_min_rev_growth')
        if roe is not None and min_roe is not None and float(roe) < float(min_roe):
            return False
        if de is not None and max_de is not None and float(de) > float(max_de):
            return False
        if rev is not None and min_rev is not None and float(rev) < float(min_rev):
            return False
    return True


class USMssRegimePlugin(RegimePlugin):
    id = 'us_mss'
    name = '美股 MSS 市场温度 + 大盘熔断'

    def evaluate(
        self,
        eval_date: pd.Timestamp,
        ctx: MarketContext,
        params: dict[str, Any],
    ) -> RegimeDecision:
        mss_val = float(ctx.mss_series.get(eval_date, 0.0)) if not ctx.mss_series.empty else 0.0
        bull_thr = float(us_param(params, 'mss_bull_threshold'))
        bear_thr = float(us_param(params, 'mss_bear_threshold'))
        base_max_pos = int(us_param(params, 'max_positions'))

        if mss_val >= bull_thr:
            state_name = 'bull'
            eff_max_pos = int(us_param(params, 'mss_bull_max_pos'))
            eff_trail_act = float(us_param(params, 'mss_bull_trail_activate'))
            eff_trail_pct = float(us_param(params, 'mss_bull_trail_pct'))
        elif mss_val < bear_thr:
            state_name = 'bear'
            eff_max_pos = int(us_param(params, 'mss_bear_max_pos'))
            eff_trail_act = float(us_param(params, 'mss_bear_trail_activate'))
            eff_trail_pct = float(us_param(params, 'mss_bear_trail_pct'))
        else:
            state_name = 'neutral'
            eff_max_pos = base_max_pos
            eff_trail_act = float(us_param(params, 'trail_stop_activate_pct'))
            eff_trail_pct = float(us_param(params, 'trail_stop_pct'))

        # 回测显式指定 top 时（如果设置了 cap_max_positions=True）不超出 base_max_pos
        if params.get('cap_by_max_positions', False):
            eff_max_pos = min(eff_max_pos, base_max_pos)

        breadth_val = ctx.breadth_series.get(eval_date) if not ctx.breadth_series.empty else None
        breadth_min = float(us_param(params, 'breadth_min_pct'))
        breadth_max_pos = int(us_param(params, 'breadth_max_pos'))
        breadth_weak = breadth_val is not None and pd.notna(breadth_val) and float(breadth_val) < breadth_min
        if breadth_weak:
            eff_max_pos = min(eff_max_pos, breadth_max_pos)

        spy_ret = ctx.spy_rolling_ret.get(eval_date) if not ctx.spy_rolling_ret.empty else None
        spy_brake_pct = float(us_param(params, 'spy_brake_pct'))
        spy_brake = spy_ret is not None and pd.notna(spy_ret) and float(spy_ret) <= spy_brake_pct

        vix_val = ctx.vix_close.get(eval_date) if not ctx.vix_close.empty else None
        vix_brake_level = float(us_param(params, 'vix_brake_level'))
        vix_brake = vix_val is not None and pd.notna(vix_val) and float(vix_val) >= vix_brake_level

        allow_new = not (spy_brake or vix_brake)
        block_reason = None
        if spy_brake:
            block_reason = f'触发 SPY 急跌熔断（≤ {spy_brake_pct:.0%}），暂停新开仓'
        elif vix_brake:
            block_reason = f'触发 VIX 恐慌熔断（≥ {vix_brake_level:.0f}），暂停新开仓'

        return RegimeDecision(
            state=state_name,
            score=round(mss_val, 4),
            allow_new=allow_new,
            eff_max_pos=int(eff_max_pos),
            eff_trail_activate=float(eff_trail_act),
            eff_trail_pct=float(eff_trail_pct),
            force_flat=False,
            brake_flags={'spy_brake': bool(spy_brake), 'vix_brake': bool(vix_brake), 'breadth_weak': bool(breadth_weak)},
            block_reason=block_reason,
        )


class RSMomentumPlugin(StrategyPlugin):
    id = 'rs_momentum'
    name = '美股 RS 趋势动量'
    market = 'us'
    description = '相对 SPY 超额收益 + 50日突破 + 放量 + 回撤过滤 + 短期趋势，客观严格单路选股'
    default_params = {
        'rs_period': 63,
        'rs_weights': '',
        'breakout_proximity_pct': 0.05,
        'vol_shrink_ratio': 0.7,
        'max_positions': 8,
        'position_pct': 0.15,
        'cash_reserve_pct': 0.05,
        'max_per_sector': 3,
    }
    param_schema = [
        {'key': 'rs_period', 'label': 'RS 周期(日)', 'type': 'int', 'default': 63, 'min': 10, 'max': 252},
        {'key': 'breakout_proximity_pct', 'label': '突破宽松度', 'type': 'float', 'default': 0.05, 'min': 0.0, 'max': 0.2},
        {'key': 'max_positions', 'label': '基准最大持仓', 'type': 'int', 'default': 8, 'min': 1, 'max': 20},
        {'key': 'position_pct', 'label': '单仓占比', 'type': 'float', 'default': 0.15, 'min': 0.05, 'max': 0.5},
        {'key': 'max_per_sector', 'label': '单行业上限', 'type': 'int', 'default': 3, 'min': 1, 'max': 10},
    ]

    def prepare(self, ctx: MarketContext, params: dict[str, Any]) -> dict[str, Any]:
        strat = RSMomentum(
            rs_period=int(params.get('rs_period', 63)),
            rs_weights=str(params.get('rs_weights', '') or ''),
            vol_shrink_ratio=float(params.get('vol_shrink_ratio', 0.7)),
            breakout_proximity_pct=float(params.get('breakout_proximity_pct', 0.05)),
        )
        strat.set_spy(ctx.bench_close)
        signals: dict[str, pd.DataFrame] = {}
        for sym, df in ctx.tradable_pool.items():
            if is_non_tradable_symbol(sym):
                continue
            try:
                signals[sym] = strat.generate_signals(df)
            except Exception:
                pass
        allowed = {sym: _is_us_symbol_allowed(sym, ctx.info_map, params) for sym in ctx.tradable_pool}
        return {'signals': signals, 'allowed': allowed}

    def select_buys(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        selling_syms: set[str] | None = None,
    ) -> list[OrderIntent]:
        if not regime.allow_new:
            return []
        main_pos = state.main_positions()
        sell_set = set(selling_syms or set()) | {s for s, p in main_pos.items() if p.pending_exit_reason}
        active_held = {s: p for s, p in main_pos.items() if s not in sell_set}
        free_slots = regime.eff_max_pos - len(active_held)
        if free_slots <= 0:
            return []

        signals: dict[str, pd.DataFrame] = prepared.get('signals', {})
        allowed: dict[str, bool] = prepared.get('allowed', {})

        cands: list[dict[str, Any]] = []
        for sym, sig_df in signals.items():
            if sym in active_held or sym in sell_set or is_non_tradable_symbol(sym):
                continue
            if eval_date not in sig_df.index or not allowed.get(sym, False):
                continue
            row = sig_df.loc[eval_date]
            if int(row['signal']) == 1:
                vma = row.get('vol_ma20')
                vr = float(row['volume'] / vma) if (vma and pd.notna(vma) and float(vma) > 0) else 0.0
                cands.append({
                    'symbol': sym,
                    'rs_score': float(row['rs_score']),
                    'vol_ratio': vr,
                    'sector': ctx.sector_map.get(sym, 'Unknown'),
                    'close': float(ctx.stock_data[sym].loc[eval_date, 'close']),
                })
        cands.sort(key=lambda x: x['rs_score'], reverse=True)

        max_per_sector = int(params.get('max_per_sector', 3))
        sector_counts: dict[str, int] = {}
        for s in active_held:
            sec = ctx.sector_map.get(s, 'Unknown')
            sector_counts[sec] = sector_counts.get(sec, 0) + 1

        selected: list[OrderIntent] = []
        for c in cands:
            if len(selected) >= free_slots:
                break
            sec = c['sector']
            if sector_counts.get(sec, 0) >= max_per_sector:
                continue
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            selected.append(OrderIntent(
                symbol=c['symbol'],
                side='BUY',
                sleeve='main',
                score=c['rs_score'],
                reason=f"RS={c['rs_score']:+.2%}",
                meta={
                    'rs_score': c['rs_score'],
                    'vol_ratio': c['vol_ratio'],
                    'sector': sec,
                    'close': c['close'],
                    'pool': 'index_base',
                },
            ))
        return selected

    def extra_sells(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
    ) -> dict[str, str]:
        del regime
        out: dict[str, str] = {}
        signals: dict[str, pd.DataFrame] = prepared.get('signals', {})
        rs_decay_enabled = bool(params.get('rs_decay_enabled', True))
        rs_decay_min_profit = float(params.get('rs_decay_min_profit', 0.10))
        rs_decay_threshold = float(params.get('rs_decay_threshold', -0.03))
        for sym, pos in state.main_positions().items():
            df = ctx.stock_data.get(sym)
            sig_df = signals.get(sym)
            if df is None or sig_df is None or eval_date not in df.index or eval_date not in sig_df.index:
                continue
            close_p = float(df.loc[eval_date, 'close'])
            ret = (close_p - pos.avg_cost) / pos.avg_cost if pos.avg_cost > 0 else 0.0
            sig_row = sig_df.loc[eval_date]
            if int(sig_row['signal']) == -1:
                out[sym] = '量价背离'
            elif rs_decay_enabled and ret >= rs_decay_min_profit and float(sig_row.get('rs_score', 0.0)) < rs_decay_threshold:
                out[sym] = 'RS衰退'
        return out


class DynamicFactorPlugin(RSMomentumPlugin):
    id = 'dynamic_factor'
    name = '美股动态因子组合'
    market = 'us'
    description = '按因子注册表自由组合技术因子（用于美股回测对比与实验）'

    def prepare(self, ctx: MarketContext, params: dict[str, Any]) -> dict[str, Any]:
        factors = list(params.get('factors') or ['rs_score', 'breakout', 'volume_surge', 'drawdown_filter', 'trend_filter'])
        factor_params = dict(params.get('factor_params') or {})
        strat = DynamicFactorStrategy(factors, factor_params)
        strat.set_spy(ctx.bench_close)
        signals: dict[str, pd.DataFrame] = {}
        for sym, df in ctx.tradable_pool.items():
            if is_non_tradable_symbol(sym):
                continue
            try:
                sig = strat.generate_signals(df)
                if 'rs_score' not in sig.columns:
                    sig['rs_score'] = 0.0
                if 'vol_ma20' not in sig.columns:
                    sig['vol_ma20'] = df['volume'].rolling(20).mean()
                signals[sym] = sig
            except Exception:
                pass
        allowed = {sym: _is_us_symbol_allowed(sym, ctx.info_map, params) for sym in ctx.tradable_pool}
        return {'signals': signals, 'allowed': allowed}


class USLayeredExitPlugin(ExitPlugin):
    id = 'us_layered_exit'
    name = '美股多层风控止损（ATR / 分级移动 / 时间 / 背离 / RS衰退）'

    def check_exits(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        strategy_extra_sells: dict[str, str],
    ) -> dict[str, str]:
        del prepared
        sells: dict[str, str] = {}
        atr_mult = float(us_param(params, 'atr_stop_multiplier'))
        atr_floor = float(us_param(params, 'atr_stop_floor'))
        stop_loss_pct = float(us_param(params, 'stop_loss_pct'))
        t1_thr = float(us_param(params, 'trail_stop_tier1_threshold'))
        t2_thr = float(us_param(params, 'trail_stop_tier2_threshold'))
        t1_pct = float(us_param(params, 'trail_stop_tier1_pct'))
        t2_pct = float(us_param(params, 'trail_stop_tier2_pct'))
        time_days = int(us_param(params, 'time_stop_days'))
        time_min_ret = float(us_param(params, 'time_stop_min_return'))

        for sym, pos in state.main_positions().items():
            if pos.pending_exit_reason:
                sells[sym] = pos.pending_exit_reason
                continue
            df = ctx.stock_data.get(sym)
            if df is None or eval_date not in df.index or pos.avg_cost <= 0:
                continue
            close_p = float(df.loc[eval_date, 'close'])
            ret = (close_p - pos.avg_cost) / pos.avg_cost
            peak_p = max(pos.peak_price, close_p)

            if pos.atr_at_entry is not None and pos.atr_at_entry > 0:
                stop_line = max(atr_floor, -(atr_mult * pos.atr_at_entry / pos.avg_cost))
            else:
                stop_line = stop_loss_pct
            if ret <= stop_line:
                sells[sym] = '止损'
                continue

            peak_ret = (peak_p - pos.avg_cost) / pos.avg_cost
            trail_ret = (close_p - peak_p) / peak_p if peak_p > 0 else 0.0
            if peak_ret >= t2_thr:
                trail_trigger = t2_pct
            elif peak_ret >= t1_thr:
                trail_trigger = t1_pct
            else:
                trail_trigger = regime.eff_trail_pct

            if peak_ret >= regime.eff_trail_activate and trail_ret <= trail_trigger:
                sells[sym] = '移动止损'
                continue

            days_held = _trading_days_between(ctx.all_dates, pos.entry_date, eval_date)
            if time_days > 0 and days_held >= time_days and ret < time_min_ret:
                sells[sym] = '时间止损'
                continue

            if sym in strategy_extra_sells:
                sells[sym] = strategy_extra_sells[sym]
        return sells

    def estimate_position_stop(
        self,
        pos: PositionState,
        reg_state: str,
        eff_trail_pct: float,
        params: dict[str, Any],
    ) -> tuple[float | None, str]:
        avg_cost = float(pos.avg_cost)
        if avg_cost <= 0:
            return None, '-'
        peak_p = max(float(pos.peak_price), avg_cost)
        peak_ret = (peak_p - avg_cost) / avg_cost
        atr_mult = float(us_param(params, 'atr_stop_multiplier'))
        atr_floor = float(us_param(params, 'atr_stop_floor'))
        if pos.atr_at_entry is not None and pos.atr_at_entry > 0:
            hard_line = max(atr_floor, -(atr_mult * pos.atr_at_entry / avg_cost))
            hard_label = 'ATR止损'
        else:
            hard_line = float(us_param(params, 'stop_loss_pct'))
            hard_label = '硬止损'
        hard_p = avg_cost * (1.0 + hard_line)
        trail_act = float(us_param(params, 'trail_stop_activate_pct'))
        if reg_state == 'bull':
            trail_act = float(us_param(params, 'mss_bull_trail_activate'))
        elif reg_state == 'bear':
            trail_act = float(us_param(params, 'mss_bear_trail_activate'))
        if peak_ret >= trail_act:
            t1_thr = float(us_param(params, 'trail_stop_tier1_threshold'))
            t2_thr = float(us_param(params, 'trail_stop_tier2_threshold'))
            if peak_ret >= t2_thr:
                tp = float(us_param(params, 'trail_stop_tier2_pct'))
            elif peak_ret >= t1_thr:
                tp = float(us_param(params, 'trail_stop_tier1_pct'))
            else:
                tp = eff_trail_pct
            trail_p = peak_p * (1.0 + tp)
            if trail_p >= hard_p:
                return round(trail_p, 2), '移动止盈'
        return round(hard_p, 2), hard_label

    def estimate_initial_stop(
        self,
        ref_price: float,
        atr_val: float | None,
        params: dict[str, Any],
    ) -> tuple[float | None, float | None, str]:
        if ref_price <= 0:
            return None, None, '-'
        atr_mult = float(us_param(params, 'atr_stop_multiplier'))
        atr_floor = float(us_param(params, 'atr_stop_floor'))
        if atr_val is not None and atr_val > 0:
            hard_line = max(atr_floor, -(atr_mult * atr_val / ref_price))
            return round(ref_price * (1.0 + hard_line), 2), round(hard_line, 4), 'ATR止损'
        hard_line = float(us_param(params, 'stop_loss_pct'))
        return round(ref_price * (1.0 + hard_line), 2), round(hard_line, 4), '硬止损'


class USSimpleEMAExitPlugin(ExitPlugin):
    id = 'us_simple_ema_exit'
    name = '美股精简出场（硬止损 + EMA21 连续两日破位）'

    def check_exits(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        strategy_extra_sells: dict[str, str],
    ) -> dict[str, str]:
        del regime, prepared, strategy_extra_sells
        sells: dict[str, str] = {}
        stop_loss_pct = float(params.get('stop_loss_pct', us_param(params, 'simple_stop_loss_pct')))
        for sym, pos in state.main_positions().items():
            if pos.pending_exit_reason:
                sells[sym] = pos.pending_exit_reason
                continue
            df = ctx.stock_data.get(sym)
            if df is None or eval_date not in df.index or pos.avg_cost <= 0:
                continue
            close_p = float(df.loc[eval_date, 'close'])
            ret = (close_p - pos.avg_cost) / pos.avg_cost
            if ret <= stop_loss_pct:
                sells[sym] = '硬止损'
                continue
            ema = ctx.ema21_series.get(sym)
            if ema is None and not df.empty:
                # 惰性计算并回填缓存，防止外部未传 compute_ema21=True 时静默失效
                ema = df['close'].astype(float).ewm(span=21, adjust=False).mean()
                ctx.ema21_series[sym] = ema
            if ema is not None and eval_date in ema.index:
                pe = int(ema.index.get_loc(eval_date))
                if pe >= 1:
                    c_t1 = float(df['close'].iloc[pe - 1])
                    if close_p < float(ema.iloc[pe]) and c_t1 < float(ema.iloc[pe - 1]):
                        sells[sym] = '跌破EMA21两日'
        return sells

    def estimate_position_stop(
        self,
        pos: PositionState,
        reg_state: str,
        eff_trail_pct: float,
        params: dict[str, Any],
    ) -> tuple[float | None, str]:
        del reg_state, eff_trail_pct
        avg_cost = float(pos.avg_cost)
        if avg_cost <= 0:
            return None, '-'
        hard_p = avg_cost * (1.0 + float(params.get('stop_loss_pct', us_param(params, 'simple_stop_loss_pct'))))
        return round(hard_p, 2), '硬止损/EMA21'

    def estimate_initial_stop(
        self,
        ref_price: float,
        atr_val: float | None,
        params: dict[str, Any],
    ) -> tuple[float | None, float | None, str]:
        del atr_val
        if ref_price <= 0:
            return None, None, '-'
        hard_line = float(params.get('stop_loss_pct', us_param(params, 'simple_stop_loss_pct')))
        return round(ref_price * (1.0 + hard_line), 2), round(hard_line, 4), '硬止损/EMA21'


class PanicBulletPlugin(ReservePlugin):
    """美股恐慌子弹池插件（默认预留总净值 10%）：VIX >= 35 且 SPY 回撤 >= 15% 时分 3 批买 SPY。"""

    id = 'panic_bullet'
    name = '美股恐慌子弹（10% SPY 逆向抄底子账户）'

    def __init__(self, target_symbol: str = 'SPY'):
        if is_non_tradable_symbol(target_symbol):
            raise ValueError(f'恐慌子弹禁止使用不可交易标的: {target_symbol}')
        self.target_symbol = target_symbol

    def rebalance_idle(self, state: PortfolioState, total_nav: float, params: dict[str, Any]) -> None:
        if not state.bullet.enabled:
            return
        if state.bullet_positions() or state.bullet.tranches_used > 0 or state.bullet.frozen_budget > 0:
            return
        reserve_pct = max(0.0, min(0.5, float(params.get('reserve_pct', state.bullet.reserve_pct))))
        state.bullet.reserve_pct = reserve_pct
        target_bullet = max(0.0, total_nav * reserve_pct)
        delta = target_bullet - state.bullet.cash
        if delta > 1e-6:
            transfer = min(delta, max(0.0, state.cash))
            state.cash -= transfer
            state.bullet.cash += transfer
        elif delta < -1e-6:
            transfer = min(-delta, max(0.0, state.bullet.cash))
            state.bullet.cash -= transfer
            state.cash += transfer

    def evaluate(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        ctx: MarketContext,
        params: dict[str, Any],
    ) -> list[OrderIntent]:
        if not state.bullet.enabled:
            return []
        target_sym = str(params.get('target_symbol', self.target_symbol)).upper()
        if is_non_tradable_symbol(target_sym):
            raise ValueError(f'恐慌子弹禁止交易波动率/指数标的: {target_sym}')

        vix_val = ctx.vix_close.get(eval_date) if not ctx.vix_close.empty else None
        spy_dd = ctx.spy_252d_dd.get(eval_date) if not ctx.spy_252d_dd.empty else None
        vix_f = float(vix_val) if (vix_val is not None and pd.notna(vix_val)) else None
        dd_f = float(spy_dd) if (spy_dd is not None and pd.notna(spy_dd)) else None

        vix_entry = float(params.get('vix_entry', 35.0))
        spy_dd_entry = float(params.get('spy_dd_entry', -0.15))
        tranches = max(1, int(params.get('tranches', 3)))
        min_interval = max(1, int(params.get('min_interval_days', 5)))
        vix_exit = float(params.get('vix_exit', 20.0))
        max_hold_days = max(1, int(params.get('max_hold_days', 120)))

        bullet_pos = state.bullet_positions()
        # 1) 检查退出条件：VIX < 20 或 持有满 120 个交易日
        if bullet_pos:
            held_days = _trading_days_between(ctx.all_dates, state.bullet.entry_date, eval_date)
            exit_reason = None
            if vix_f is not None and vix_f < vix_exit:
                exit_reason = f'恐慌子弹退出(VIX={vix_f:.1f}<{vix_exit:.0f})'
            elif held_days >= max_hold_days:
                exit_reason = f'恐慌子弹退出(满{max_hold_days}交易日)'
            if exit_reason:
                return [
                    OrderIntent(
                        symbol=sym,
                        side='SELL',
                        sleeve='bullet',
                        reason=exit_reason,
                    )
                    for sym in bullet_pos
                ]

        # 2) 检查加仓条件：VIX >= 35 且 SPY 回撤 >= 15%，间隔 >= 5 交易日，最多 3 批
        if state.bullet.tranches_used >= tranches or state.bullet.cash <= 0:
            return []
        if vix_f is None or dd_f is None:
            return []
        if vix_f < vix_entry or dd_f > spy_dd_entry:
            return []
        if state.bullet.last_buy_date is not None:
            gap = _trading_days_between(ctx.all_dates, state.bullet.last_buy_date, eval_date)
            if gap < min_interval:
                return []

        frozen = state.bullet.frozen_budget if state.bullet.frozen_budget > 0 else state.bullet.cash
        next_idx = state.bullet.tranches_used + 1
        if next_idx >= tranches:
            budget = state.bullet.cash
        else:
            budget = min(state.bullet.cash, frozen / tranches)
        if budget <= 0:
            return []

        return [OrderIntent(
            symbol=target_sym,
            side='BUY',
            sleeve='bullet',
            score=vix_f,
            target_budget=float(budget),
            reason=f'恐慌子弹第{next_idx}/{tranches}批(VIX={vix_f:.1f},SPY回撤={dd_f:.1%})',
            meta={'vix': vix_f, 'spy_dd': dd_f, 'tranche': next_idx, 'tranches': tranches},
        )]


# ══════════════════════════════════════════════════════════════════
#  A 股插件实现
# ══════════════════════════════════════════════════════════════════


class CNRegimePlugin(RegimePlugin):
    id = 'cn_regime'
    name = 'A股大盘温度自适应（支持严格避险 / 弱市轻仓 / 关闭）'

    def evaluate(
        self,
        eval_date: pd.Timestamp,
        ctx: MarketContext,
        params: dict[str, Any],
    ) -> RegimeDecision:
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        max_pos = int(params.get('max_positions', dflt.get('max_positions', 4)))
        trail_act = float(params.get('trail_activate_pct', dflt.get('trail_activate_pct', 0.12)))
        trail_pct = float(params.get('trail_stop_pct', dflt.get('trail_stop_pct', -0.06)))

        bear_mode = str(params.get('bear_mode') or ('strict_zero' if params.get('regime_enabled', True) else 'off'))
        force_flat_in_bear = bool(params.get('force_flat_in_bear', False))

        reg_df = ctx.cn_regime_df
        if reg_df is not None and eval_date in reg_df.index:
            row = reg_df.loc[eval_date]
            reg_state = str(row['state'])
            reg_score = float(row['score'])
            brake = bool(row['brake'])
        else:
            reg_state, reg_score, brake = 'neutral', 0.0, False

        if bear_mode == 'off':
            return RegimeDecision(
                state=reg_state,
                score=reg_score,
                allow_new=True,
                eff_max_pos=max_pos,
                eff_trail_activate=trail_act,
                eff_trail_pct=trail_pct,
                force_flat=False,
                brake_flags={'brake': brake},
            )

        if reg_state == 'bear':
            if force_flat_in_bear:
                return RegimeDecision(
                    state='bear',
                    score=reg_score,
                    allow_new=False,
                    eff_max_pos=0,
                    eff_trail_activate=trail_act,
                    eff_trail_pct=trail_pct * 0.65,
                    force_flat=True,
                    brake_flags={'brake': brake},
                    block_reason='大盘弱市避险（触发弱市清仓）',
                )
            if bear_mode == 'guarded_bear':
                if brake:
                    return RegimeDecision(
                        state='bear',
                        score=reg_score,
                        allow_new=False,
                        eff_max_pos=0,
                        eff_trail_activate=trail_act,
                        eff_trail_pct=trail_pct * 0.65,
                        force_flat=False,
                        brake_flags={'brake': brake},
                        block_reason='当前触发基准20日急跌熔断，受控轻仓已暂停新开仓',
                    )
                pct_cap = float(params.get('guarded_bear_rs_pct', 0.10))
                return RegimeDecision(
                    state='bear',
                    score=reg_score,
                    allow_new=True,
                    eff_max_pos=1,
                    eff_trail_activate=trail_act,
                    eff_trail_pct=trail_pct * 0.65,
                    force_flat=False,
                    max_rs_percentile=pct_cap,
                    brake_flags={'brake': brake},
                    block_reason=None,
                )
            if bear_mode == 'light_bear':
                pct_cap = float(params.get('light_bear_rs_pct', 0.05))
                return RegimeDecision(
                    state='bear',
                    score=reg_score,
                    allow_new=True,
                    eff_max_pos=1,
                    eff_trail_activate=trail_act,
                    eff_trail_pct=trail_pct * 0.65,
                    force_flat=False,
                    max_rs_percentile=pct_cap,
                    brake_flags={'brake': brake},
                    block_reason=None,
                )

        eff_max_pos, eff_trail_limit, allow_new = effective_regime_limits(reg_state, max_pos, trail_pct)
        block_reason = None if allow_new else '当前处于弱市避险状态，大盘温度风控已暂停新开仓'
        return RegimeDecision(
            state=reg_state,
            score=reg_score,
            allow_new=bool(allow_new),
            eff_max_pos=int(eff_max_pos),
            eff_trail_activate=trail_act,
            eff_trail_pct=float(eff_trail_limit),
            force_flat=False,
            brake_flags={'brake': brake},
            block_reason=block_reason,
        )


class CNRsMomentumPlugin(StrategyPlugin):
    id = 'cn_rs_momentum'
    name = 'A股 RS 趋势动量'
    market = 'cn'
    description = '相对板块基准超额收益 + 60日突破 + 放量 + 均线多头 + 防涨停追高'
    default_params = {
        'max_positions': 4,
        'position_pct': 0.25,
        'time_stop_days': 20,
        'time_stop_min_return': 0.03,
        'breakout_proximity_pct': 0.05,
        'vol_surge_ratio': 1.2,
        'max_entry_slippage': 0.02,
    }
    param_schema = [
        {'key': 'max_positions', 'label': '最大持仓数', 'type': 'int', 'default': 4, 'min': 1, 'max': 15},
        {'key': 'position_pct', 'label': '单仓占比', 'type': 'float', 'default': 0.25, 'min': 0.05, 'max': 0.5},
        {'key': 'rs_period', 'label': 'RS 周期(日)', 'type': 'int', 'default': 63, 'min': 10, 'max': 120},
    ]

    def prepare(self, ctx: MarketContext, params: dict[str, Any]) -> dict[str, Any]:
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        strat = CNRsMomentumStrategy(
            rs_period=int(params.get('rs_period') or dflt.get('rs_period', 63)),
            rs_weights=str(params.get('rs_weights', '') or ''),
            breakout_proximity_pct=float(params.get('breakout_proximity_pct', 0.05)),
            vol_surge_ratio=float(params.get('vol_surge_ratio', 1.2)),
            avoid_limit_up_pct=float(params.get('avoid_limit_up_pct') or dflt.get('avoid_limit_up_pct', 0.095)),
        )
        strat.set_benchmark(ctx.bench_close)
        signals: dict[str, pd.DataFrame] = {}
        for code, df in ctx.tradable_pool.items():
            try:
                signals[code] = strat.generate_signals(df)
            except Exception:
                pass
        return {'signals': signals}

    def select_buys(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        selling_syms: set[str] | None = None,
    ) -> list[OrderIntent]:
        del params, selling_syms
        if not regime.allow_new:
            return []
        main_pos = state.main_positions()
        signals: dict[str, pd.DataFrame] = prepared.get('signals', {})

        # 若启用弱市轻仓（max_rs_percentile=0.05），先按当日全池 RS 排名确定前 5% 阈值名单
        top_allowed_codes: set[str] | None = None
        if regime.max_rs_percentile is not None:
            pool_rs: list[tuple[str, float]] = []
            for code, sig_df in signals.items():
                if eval_date in sig_df.index:
                    rs_v = _clean_float(sig_df.loc[eval_date, 'rs_score'], float('nan'))
                    if math.isfinite(rs_v):
                        pool_rs.append((code, rs_v))
            if pool_rs:
                pool_rs.sort(key=lambda x: x[1], reverse=True)
                keep_n = max(1, int(math.ceil(len(pool_rs) * float(regime.max_rs_percentile))))
                top_allowed_codes = {c for c, _ in pool_rs[:keep_n]}
            else:
                top_allowed_codes = set()

        buys: list[OrderIntent] = []
        for code, sig_df in signals.items():
            if code in main_pos or eval_date not in sig_df.index:
                continue
            if top_allowed_codes is not None and code not in top_allowed_codes:
                continue
            row = sig_df.loc[eval_date]
            if int(row['signal']) == 1:
                score = round(_clean_float(row['rs_score']), 4)
                buys.append(OrderIntent(
                    symbol=code,
                    side='BUY',
                    sleeve='main',
                    score=score,
                    reason='RS动量买入' + ('(弱市Top5%)' if top_allowed_codes is not None else ''),
                    meta={
                        'name': ctx.names.get(code, code),
                        'close': round(float(row['close']), 2),
                        'score_label': 'RS评分',
                        'vol_ratio': round(_clean_float(row.get('vol_ratio')), 2),
                    },
                ))
        buys.sort(key=lambda x: x.score, reverse=True)
        return buys


class CNRotationPlugin(StrategyPlugin):
    id = 'cn_rotation'
    name = 'A股周期动能轮动'
    market = 'cn'
    description = '按固定交易日周期对板块全池横截面综合动能打分，持有 TopN 龙头'
    default_params = {
        'max_positions': 4,
        'position_pct': 0.25,
        'rebalance_days': 10,
        'rotation_top_n': 4,
        'max_entry_slippage': 0.02,
    }
    param_schema = [
        {'key': 'rebalance_days', 'label': '调仓周期(日)', 'type': 'int', 'default': 10, 'min': 2, 'max': 60},
        {'key': 'rotation_top_n', 'label': '轮动 TopN', 'type': 'int', 'default': 4, 'min': 1, 'max': 15},
        {'key': 'max_positions', 'label': '最大持仓数', 'type': 'int', 'default': 4, 'min': 1, 'max': 15},
        {'key': 'position_pct', 'label': '单仓占比', 'type': 'float', 'default': 0.25, 'min': 0.05, 'max': 0.5},
    ]

    def adjust_regime(
        self,
        regime: RegimeDecision,
        params: dict[str, Any],
        state: PortfolioState | None = None,
    ) -> RegimeDecision:
        rot_top_n = max(1, int(params.get('rotation_top_n') or params.get('max_positions', 4)))
        new_max = max(1, min(regime.eff_max_pos, rot_top_n)) if regime.allow_new else 0
        new_block = regime.block_reason
        if state is not None and regime.allow_new and new_block is None:
            rebalance_days = max(1, int(params.get('rebalance_days', 10)))
            if state.eval_day_counter % rebalance_days != 0:
                rem = rebalance_days - (state.eval_day_counter % rebalance_days)
                new_block = f'非轮动调仓日（距下次调仓还有 {rem} 个交易日）'
        return replace(regime, eff_max_pos=new_max, block_reason=new_block)

    def _compute_targets(
        self,
        eval_date: pd.Timestamp,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        avoid_lup = float(params.get('avoid_limit_up_pct') or dflt.get('avoid_limit_up_pct', 0.095))
        rot_top_n = max(1, int(params.get('rotation_top_n') or params.get('max_positions', 4)))
        rot_top = max(1, min(rot_top_n, regime.eff_max_pos)) if regime.allow_new else 0
        if rot_top <= 0:
            return []
        cache: dict[tuple, list[dict[str, Any]]] = prepared.setdefault('_cn_rotation_targets', {})
        cache_key = (eval_date, rot_top, regime.max_rs_percentile, avoid_lup)
        if cache_key in cache:
            return cache[cache_key]
        ranked = compute_rotation_scores(
            ctx.tradable_pool,
            ctx.bench_close,
            eval_date,
            avoid_limit_up_pct=avoid_lup,
            names=ctx.names,
        )
        if regime.max_rs_percentile is not None and ranked:
            keep_n = max(1, int(math.ceil(len(ranked) * float(regime.max_rs_percentile))))
            ranked = ranked[:keep_n]
        eligible = [r for r in ranked if not r.get('near_limit_up')]
        result = eligible[:rot_top]
        cache[cache_key] = result
        return result

    def extra_sells(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
    ) -> dict[str, str]:
        rebalance_days = max(1, int(params.get('rebalance_days', 10)))
        if state.eval_day_counter % rebalance_days != 0 or not regime.allow_new:
            return {}
        targets = self._compute_targets(eval_date, regime, ctx, prepared, params)
        target_set = {r['symbol'] for r in targets}
        return {
            sym: '轮动调出'
            for sym in state.main_positions()
            if sym not in target_set
        }

    def select_buys(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        selling_syms: set[str] | None = None,
    ) -> list[OrderIntent]:
        del selling_syms
        rebalance_days = max(1, int(params.get('rebalance_days', 10)))
        if state.eval_day_counter % rebalance_days != 0 or not regime.allow_new:
            return []
        targets = self._compute_targets(eval_date, regime, ctx, prepared, params)
        main_pos = state.main_positions()
        buys: list[OrderIntent] = []
        for r in targets:
            sym = r['symbol']
            if sym in main_pos:
                continue
            buys.append(OrderIntent(
                symbol=sym,
                side='BUY',
                sleeve='main',
                score=round(_clean_float(r['composite']), 2),
                reason='轮动调入' + ('(弱市Top5%)' if regime.max_rs_percentile is not None else ''),
                meta={
                    'name': r.get('name') or ctx.names.get(sym, sym),
                    'close': round(float(r['close']), 2),
                    'score_label': '轮动分',
                    'vol_ratio': None,
                },
            ))
        return buys


class CNNWavePlugin(StrategyPlugin):
    id = 'cn_n_wave'
    name = 'A股 首板回踩N字'
    market = 'cn'
    description = '放量首板/起爆基因 + 缩量洗盘不破首板开盘价 + 右侧二波点火（板块自适应：主板/科创放量反包 · 创业板回踩转阳）'
    default_params = {
        'n_entry_mode': 'auto',
        'max_positions': 4,
        'position_pct': 0.25,
        'max_pullback_days': 10,
        'shrink_vol_ratio': 0.60,
        'time_stop_days': 12,
        'time_stop_min_return': 0.03,
        'max_entry_slippage': 0.02,
    }
    param_schema = [
        {
            'key': 'n_entry_mode',
            'label': '买点触发模式',
            'type': 'select',
            'default': 'auto',
            'options': [
                {'value': 'auto', 'label': '板块自适应（主板/科创反包 · 创业板回踩）'},
                {'value': 'breakout', 'label': '放量反包突破（N字确认）'},
                {'value': 'pullback', 'label': '缩量回踩转阳（低吸潜伏）'},
                {'value': 'combo', 'label': '双买点融合'},
            ],
        },
        {'key': 'max_positions', 'label': '最大持仓数', 'type': 'int', 'default': 4, 'min': 1, 'max': 15},
        {'key': 'position_pct', 'label': '单仓占比', 'type': 'float', 'default': 0.25, 'min': 0.05, 'max': 0.5},
        {'key': 'max_pullback_days', 'label': '最大回踩天数', 'type': 'int', 'default': 10, 'min': 3, 'max': 20},
        {'key': 'shrink_vol_ratio', 'label': '缩量阈值(占首板量)', 'type': 'float', 'default': 0.60, 'min': 0.30, 'max': 0.90},
        {'key': 'time_stop_days', 'label': '时间止损(日)', 'type': 'int', 'default': 12, 'min': 5, 'max': 30},
    ]

    def prepare(self, ctx: MarketContext, params: dict[str, Any]) -> dict[str, Any]:
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        board = str(params.get('board') or ctx.universe or 'main')
        strat = CNNWaveStrategy(
            board=board,
            entry_mode=str(params.get('n_entry_mode') or 'auto'),
            rs_period=int(params.get('rs_period') or dflt.get('rs_period', 63)),
            min_pullback_days=int(params.get('min_pullback_days', 2)),
            max_pullback_days=int(params.get('max_pullback_days', 10)),
            shrink_vol_ratio=float(params.get('shrink_vol_ratio', 0.60)),
            avoid_limit_up_pct=float(params.get('avoid_limit_up_pct') or dflt.get('avoid_limit_up_pct', 0.095)),
        )
        strat.set_benchmark(ctx.bench_close)
        signals: dict[str, pd.DataFrame] = {}
        for code, df in ctx.tradable_pool.items():
            try:
                signals[code] = strat.generate_signals(df)
            except Exception:
                pass
        return {'signals': signals}

    def select_buys(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        selling_syms: set[str] | None = None,
    ) -> list[OrderIntent]:
        del params, selling_syms
        if not regime.allow_new:
            return []
        main_pos = state.main_positions()
        signals: dict[str, pd.DataFrame] = prepared.get('signals', {})

        top_allowed_codes: set[str] | None = None
        if regime.max_rs_percentile is not None:
            pool_rs: list[tuple[str, float]] = []
            for code, sig_df in signals.items():
                if eval_date in sig_df.index:
                    rs_v = _clean_float(sig_df.loc[eval_date, 'rs_score'], float('nan'))
                    if math.isfinite(rs_v):
                        pool_rs.append((code, rs_v))
            if pool_rs:
                pool_rs.sort(key=lambda x: x[1], reverse=True)
                keep_n = max(1, int(math.ceil(len(pool_rs) * float(regime.max_rs_percentile))))
                top_allowed_codes = {c for c, _ in pool_rs[:keep_n]}
            else:
                top_allowed_codes = set()

        buys: list[OrderIntent] = []
        for code, sig_df in signals.items():
            if code in main_pos or eval_date not in sig_df.index:
                continue
            if top_allowed_codes is not None and code not in top_allowed_codes:
                continue
            row = sig_df.loc[eval_date]
            if int(row['signal']) == 1:
                score = round(_clean_float(row['rank_score']), 4)
                lag = int(row.get('gene_lag') or 0)
                tag = str(row.get('n_entry_tag') or 'N字触发')
                suffix = '(弱市精选)' if top_allowed_codes is not None else ''
                buys.append(OrderIntent(
                    symbol=code,
                    side='BUY',
                    sleeve='main',
                    score=score,
                    reason=f'首板N字·T-{lag}{tag}{suffix}',
                    meta={
                        'name': ctx.names.get(code, code),
                        'close': round(float(row['close']), 2),
                        'score_label': 'N字评分',
                        'vol_ratio': round(_clean_float(row.get('vol_ratio')), 2),
                    },
                ))
        buys.sort(key=lambda x: x.score, reverse=True)
        return buys


class CNLayeredExitPlugin(ExitPlugin):
    id = 'cn_layered_exit'
    name = 'A股板块风控止损（ATR/硬止损 + 移动止盈 + 时间止损）'

    def __init__(self, check_trailing_and_time: bool = True):
        self.check_trailing_and_time = check_trailing_and_time

    def check_exits(
        self,
        eval_date: pd.Timestamp,
        state: PortfolioState,
        regime: RegimeDecision,
        ctx: MarketContext,
        prepared: dict[str, Any],
        params: dict[str, Any],
        strategy_extra_sells: dict[str, str],
    ) -> dict[str, str]:
        del prepared
        dflt = (ctx.board_cfg or {}).get('defaults', {})
        stop_loss_pct = float(params.get('stop_loss_pct') or dflt.get('stop_loss_pct', -0.08))
        atr_mult = float(params.get('atr_stop_multiplier') or dflt.get('atr_stop_multiplier', 2.2))
        atr_floor = float(params.get('atr_stop_floor') or dflt.get('atr_stop_floor', -0.12))
        trail_act = float(params.get('trail_activate_pct') or dflt.get('trail_activate_pct', 0.12))
        time_days = int(params.get('time_stop_days', 20))
        time_min_ret = float(params.get('time_stop_min_return', 0.03))

        sells: dict[str, str] = {}
        for sym, pos in state.main_positions().items():
            if pos.pending_exit_reason:
                sells[sym] = pos.pending_exit_reason
                continue
            if regime.force_flat:
                sells[sym] = '弱市清仓'
                continue
            df = ctx.stock_data.get(sym)
            if df is None or eval_date not in df.index or pos.avg_cost <= 0:
                continue
            close_p = float(df.loc[eval_date, 'close'])
            ret = (close_p - pos.avg_cost) / pos.avg_cost
            peak_p = max(pos.peak_price, close_p)
            peak_ret = (peak_p - pos.avg_cost) / pos.avg_cost
            trail_ret = (close_p - peak_p) / peak_p if peak_p > 0 else 0.0

            if pos.atr_at_entry is not None and pos.atr_at_entry > 0:
                hard_line = max(atr_floor, -(atr_mult * pos.atr_at_entry / pos.avg_cost))
            else:
                hard_line = stop_loss_pct

            if ret <= hard_line:
                sells[sym] = '硬止损'
                continue

            if self.check_trailing_and_time:
                if peak_ret >= trail_act and trail_ret <= regime.eff_trail_pct:
                    sells[sym] = '移动止盈'
                    continue
                days_held = _trading_days_between(ctx.all_dates, pos.entry_date, eval_date)
                if time_days > 0 and days_held >= time_days and ret < time_min_ret:
                    sells[sym] = '时间止损'
                    continue

            if sym in strategy_extra_sells:
                sells[sym] = strategy_extra_sells[sym]
        return sells

    def estimate_position_stop(
        self,
        pos: PositionState,
        reg_state: str,
        eff_trail_pct: float,
        params: dict[str, Any],
    ) -> tuple[float | None, str]:
        del reg_state
        avg_cost = float(pos.avg_cost)
        if avg_cost <= 0:
            return None, '-'
        peak_p = max(float(pos.peak_price), avg_cost)
        peak_ret = (peak_p - avg_cost) / avg_cost
        if pos.atr_at_entry is not None and pos.atr_at_entry > 0:
            hard_line = max(
                float(params.get('atr_stop_floor', -0.12)),
                -(float(params.get('atr_stop_multiplier', 2.2)) * pos.atr_at_entry / avg_cost),
            )
            hard_label = 'ATR止损'
        else:
            hard_line = float(params.get('stop_loss_pct', -0.08))
            hard_label = '硬止损'
        hard_p = avg_cost * (1.0 + hard_line)
        trail_act = float(params.get('trail_activate_pct', 0.12))
        if self.check_trailing_and_time and peak_ret >= trail_act:
            trail_p = peak_p * (1.0 + eff_trail_pct)
            if trail_p >= hard_p:
                return round(trail_p, 2), '移动止盈'
        return round(hard_p, 2), hard_label

    def estimate_initial_stop(
        self,
        ref_price: float,
        atr_val: float | None,
        params: dict[str, Any],
    ) -> tuple[float | None, float | None, str]:
        if ref_price <= 0:
            return None, None, '-'
        atr_mult = float(params.get('atr_stop_multiplier', 2.2))
        atr_floor = float(params.get('atr_stop_floor', -0.12))
        if atr_val is not None and atr_val > 0:
            hard_line = max(atr_floor, -(atr_mult * atr_val / ref_price))
            return round(ref_price * (1.0 + hard_line), 2), round(hard_line, 4), 'ATR止损'
        hard_line = float(params.get('stop_loss_pct', -0.08))
        return round(ref_price * (1.0 + hard_line), 2), round(hard_line, 4), '硬止损'


@dataclass
class EngineBundle:
    """一组完整的可执行策略 + 风控 + 制度插件包。"""
    market: str
    strategy: StrategyPlugin
    regime: RegimePlugin
    exit_plugin: ExitPlugin
    rules: MarketRuleSet
    reserve: ReservePlugin | None = None
    params: dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.params is None:
            self.params = {}
