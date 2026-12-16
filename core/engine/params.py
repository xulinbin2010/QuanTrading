"""策略默认参数单一真相源（Single Source of Truth）。

美股默认值唯一派生自 config._DEFAULTS（与运行期 config.<KEY> 对齐）；
A 股默认值唯一派生自 core.cn_market.CN_BOARDS。
"""
from __future__ import annotations

from typing import Any

import config
from core.cn_market import get_board_config

# 策略层补充参数（未暴露在 config._DEFAULTS 中的引擎/策略常量）
_US_EXTRA_DEFAULTS: dict[str, Any] = {
    'rs_period': 63,
    'rs_weights': '',
    'breakout_proximity_pct': 0.05,
    'cash_reserve_pct': 0.05,
    'simple_stop_loss_pct': -0.15,
}

# param_key (lowercase) -> config._DEFAULTS key (UPPERCASE)
_US_CONFIG_KEY_MAP: dict[str, str] = {
    'vol_shrink_ratio': 'VOL_SHRINK_RATIO',
    'max_positions': 'MAX_POSITIONS',
    'position_pct': 'POSITION_PCT',
    'target_risk_per_pos': 'TARGET_RISK_PER_POS',
    'max_per_sector': 'MAX_PER_SECTOR',
    'max_entry_slippage': 'MAX_ENTRY_SLIPPAGE',
    'stop_loss_pct': 'STOP_LOSS_PCT',
    'atr_stop_multiplier': 'ATR_STOP_MULTIPLIER',
    'atr_stop_floor': 'ATR_STOP_FLOOR',
    'trail_stop_activate_pct': 'TRAIL_STOP_ACTIVATE_PCT',
    'trail_stop_pct': 'TRAIL_STOP_PCT',
    'trail_stop_tier1_threshold': 'TRAIL_STOP_TIER1_THRESHOLD',
    'trail_stop_tier1_pct': 'TRAIL_STOP_TIER1_PCT',
    'trail_stop_tier2_threshold': 'TRAIL_STOP_TIER2_THRESHOLD',
    'trail_stop_tier2_pct': 'TRAIL_STOP_TIER2_PCT',
    'time_stop_days': 'TIME_STOP_DAYS',
    'time_stop_min_return': 'TIME_STOP_MIN_RETURN',
    'rs_decay_enabled': 'RS_DECAY_ENABLED',
    'rs_decay_threshold': 'RS_DECAY_THRESHOLD',
    'rs_decay_min_profit': 'RS_DECAY_MIN_PROFIT',
    'spy_brake_period': 'SPY_BRAKE_PERIOD',
    'spy_brake_pct': 'SPY_BRAKE_PCT',
    'vix_brake_level': 'VIX_BRAKE_LEVEL',
    'breadth_min_pct': 'BREADTH_MIN_PCT',
    'breadth_max_pos': 'BREADTH_MAX_POS',
    'mss_bull_threshold': 'MSS_BULL_THRESHOLD',
    'mss_bear_threshold': 'MSS_BEAR_THRESHOLD',
    'mss_bull_max_pos': 'MSS_BULL_MAX_POS',
    'mss_bull_trail_activate': 'MSS_BULL_TRAIL_ACTIVATE',
    'mss_bull_trail_pct': 'MSS_BULL_TRAIL_PCT',
    'mss_bear_max_pos': 'MSS_BEAR_MAX_POS',
    'mss_bear_trail_activate': 'MSS_BEAR_TRAIL_ACTIVATE',
    'mss_bear_trail_pct': 'MSS_BEAR_TRAIL_PCT',
    'min_cap_b': 'MIN_CAP_B',
    'max_cap_b': 'MAX_CAP_B',
    'deny_industries': 'DENY_INDUSTRIES',
    'fund_filter_enabled': 'FUND_FILTER_ENABLED',
    'fund_min_roe': 'FUND_MIN_ROE',
    'fund_max_de': 'FUND_MAX_DE',
    'fund_min_rev_growth': 'FUND_MIN_REV_GROWTH',
}


def us_default(key: str) -> Any:
    """获取美股单个策略参数的权威默认值（来自 config._DEFAULTS 或策略常量）。"""
    cfg_key = _US_CONFIG_KEY_MAP.get(key)
    if cfg_key and cfg_key in config._DEFAULTS:
        val = config._DEFAULTS[cfg_key][0]
        return list(val) if isinstance(val, list) else val
    if key in _US_EXTRA_DEFAULTS:
        return _US_EXTRA_DEFAULTS[key]
    raise KeyError(f'未知美股策略参数: {key}')


def us_live_defaults() -> dict[str, Any]:
    """实时读取 config 全局当前值（含用户在 Web 配置页的 DB 覆写），缺失回退至权威默认值。"""
    out: dict[str, Any] = dict(_US_EXTRA_DEFAULTS)
    for param_key, cfg_key in _US_CONFIG_KEY_MAP.items():
        fallback = us_default(param_key)
        val = getattr(config, cfg_key, fallback)
        if isinstance(fallback, list):
            out[param_key] = list(val or [])
        else:
            out[param_key] = val
    return out


def us_param(params: dict[str, Any], key: str) -> Any:
    """从组合 params 字典读取美股参数，缺失或为 None 时回退至权威默认值。"""
    val = params.get(key)
    if val is None:
        return us_default(key)
    return val


def cn_board_defaults(board: str = 'main') -> dict[str, Any]:
    """从 core.cn_market.CN_BOARDS 派生 A 股指定板块的权威默认参数字典。"""
    bcfg = get_board_config(board)
    dflt = bcfg['defaults']
    return {
        'board': board,
        'max_positions': 4,
        'position_pct': 0.25,
        'rebalance_days': int(dflt.get('rebalance_days', 10)),
        'rotation_top_n': 4,
        'rs_period': int(dflt.get('rs_period', 63)),
        'stop_loss_pct': float(dflt.get('stop_loss_pct', -0.08)),
        'atr_stop_multiplier': float(dflt.get('atr_stop_multiplier', 2.2)),
        'atr_stop_floor': float(dflt.get('atr_stop_floor', -0.12)),
        'trail_activate_pct': float(dflt.get('trail_activate_pct', 0.12)),
        'trail_stop_pct': float(dflt.get('trail_stop_pct', -0.06)),
        'avoid_limit_up_pct': float(dflt.get('avoid_limit_up_pct', 0.095)),
        'time_stop_days': 20,
        'time_stop_min_return': 0.03,
        'breakout_proximity_pct': 0.05,
        'vol_surge_ratio': 1.2,
        'n_entry_mode': 'auto',
        'min_pullback_days': 2,
        'max_pullback_days': 10,
        'shrink_vol_ratio': 0.60,
        'max_entry_slippage': 0.02,
        'comm_rate': 0.00025,
        'min_comm': 5.0,
        'stamp_tax': 0.0005,
        'cash_reserve_pct': 0.0,
    }
