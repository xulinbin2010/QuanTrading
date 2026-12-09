"""A 股 RS 趋势动量策略（日线波段，纯向后看，零前瞻）。

条件（T 日收盘判定，T+1 开盘执行）：
  1. 相对强度：相对本板块基准 N 日超额收益 rs_score > 0
  2. 趋势多头：close > EMA21 且 EMA7 > EMA21 且 close > MA60
  3. 突破蓄势：close >= rolling_high(60) * (1 - breakout_proximity_pct)
  4. 放量确认：volume / vol_ma20 >= vol_surge_ratio
  5. 未深度回撤：drawdown_from_high > -0.25
  6. 防涨停追高：daily_ret < avoid_limit_up_pct（主板 <9.5%，双创 <19.0%）
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _parse_rs_weights(weights_str: str) -> list[tuple[int, float]]:
    if not weights_str:
        return []
    pairs: list[tuple[int, float]] = []
    for part in weights_str.split(','):
        part = part.strip()
        if ':' not in part:
            continue
        p_s, w_s = part.split(':', 1)
        pairs.append((int(p_s.strip()), float(w_s.strip())))
    total = sum(w for _, w in pairs)
    if total > 0:
        pairs = [(p, w / total) for p, w in pairs]
    return pairs


class CNRsMomentumStrategy:
    """A 股分板块 RS 趋势动量策略。"""

    def __init__(
        self,
        rs_period: int = 63,
        rs_weights: str = '',
        breakout_window: int = 60,
        breakout_proximity_pct: float = 0.05,
        vol_surge_ratio: float = 1.2,
        vol_shrink_ratio: float = 0.7,
        avoid_limit_up_pct: float = 0.095,
    ):
        self.rs_period = int(rs_period)
        self.rs_weights = str(rs_weights or '')
        self.breakout_window = int(breakout_window)
        self.breakout_proximity_pct = float(breakout_proximity_pct)
        self.vol_surge_ratio = float(vol_surge_ratio)
        self.vol_shrink_ratio = float(vol_shrink_ratio)
        self.avoid_limit_up_pct = float(avoid_limit_up_pct)
        self._bench_close: pd.Series | None = None

    def set_benchmark(self, bench_close: pd.Series) -> None:
        self._bench_close = bench_close.astype(float).sort_index()

    def _compute_rs(self, close: pd.Series) -> pd.Series:
        if self._bench_close is None or self._bench_close.empty:
            return pd.Series(0.0, index=close.index)
        bench = self._bench_close.reindex(close.index).ffill()
        weights = _parse_rs_weights(self.rs_weights)
        if not weights:
            stock_ret = close.pct_change(self.rs_period)
            bench_ret = bench.pct_change(self.rs_period)
            return (stock_ret - bench_ret).fillna(0.0)
        acc = pd.Series(0.0, index=close.index)
        for p, w in weights:
            acc = acc + w * (close.pct_change(p) - bench.pct_change(p)).fillna(0.0)
        return acc

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df[['open', 'high', 'low', 'close', 'volume']].copy()
        close = out['close'].astype(float)
        vol = out['volume'].astype(float)

        out['ema7'] = close.ewm(span=7, adjust=False).mean()
        out['ema21'] = close.ewm(span=21, adjust=False).mean()
        out['ma60'] = close.rolling(60).mean()
        out['vol_ma20'] = vol.rolling(20).mean()
        out['vol_ratio'] = (vol / out['vol_ma20'].replace(0, np.nan)).fillna(0.0)

        out['high_n'] = out['high'].astype(float).rolling(self.breakout_window).max()
        out['drawdown_from_high'] = (close / out['high_n'].replace(0, np.nan) - 1.0).fillna(0.0)
        out['daily_ret'] = close.pct_change(1).fillna(0.0)
        out['rs_score'] = self._compute_rs(close)

        out['breakout'] = close >= out['high_n'] * (1.0 - self.breakout_proximity_pct)
        out['vol_surge'] = out['vol_ratio'] >= self.vol_surge_ratio
        out['uptrend'] = (close > out['ema21']) & (out['ema7'] > out['ema21']) & (close > out['ma60'])
        out['not_crashed'] = out['drawdown_from_high'] > -0.25
        out['not_limit_up'] = out['daily_ret'] < self.avoid_limit_up_pct

        buy_cond = (
            (out['rs_score'] > 0)
            & out['uptrend'].fillna(False)
            & out['breakout'].fillna(False)
            & out['vol_surge'].fillna(False)
            & out['not_crashed'].fillna(False)
            & out['not_limit_up'].fillna(False)
        )

        # 量价背离参考卖出预警：创新高但缩量，或连续两日收盘低于 EMA21
        is_new_high = close >= out['high_n'].shift(1)
        vol_shrink = out['vol_ratio'] <= self.vol_shrink_ratio
        below_ema21_2d = (close < out['ema21']) & (close.shift(1) < out['ema21'].shift(1))
        sell_cond = (is_new_high & vol_shrink) | below_ema21_2d

        out['signal'] = 0
        out.loc[buy_cond, 'signal'] = 1
        out.loc[sell_cond & ~buy_cond, 'signal'] = -1
        return out
