"""A 股「首板涨停基因 + 缩量回踩 N 字突破」波段策略（日线级，纯向后看，零前瞻）。

核心逻辑（T 日收盘判定 -> T+1 开盘撮合）：
  1. 首板/起爆基因（T0 日）：
     - 涨幅达标：主板 >= +9.5%（涨停/准涨停），双创 >= +14.0%（放量起爆大阳/首板）
     - 真换手放量：高低振幅 >= 1.5%（剔除无量一字闷板），且量比 vol / vol_ma20 >= 1.3
     - 低位突破：T0 前 20 日累计涨幅未过度透支（主板 <= 28%，双创 <= 38%），且收盘站上 MA60 与 EMA21
  2. 缩量洗盘不破底（回看窗口 T0 + min_pullback_days ~ T0 + max_pullback_days）：
     - 主力成本未破：期间所有收盘价不跌破首板开盘价 O0，且 T 日收盘守住 EMA21
     - 首次平台蓄势：期间最高收盘价未大幅连板透支（主板 <= 1.12 * C0，双创 <= 1.18 * C0）
     - 分歧缩量出清：期间经历过回调分歧，且最低成交量萎缩至首板量 V0 的 shrink_vol_ratio 以下
  3. 右侧二波点火买点（T 日自身收真阳线、未封涨停且板块相对强度 RS > 0）：
     - breakout（放量反包突破，主板/科创板默认）：前期完成缩量后，T 日放量阳线反包洗盘期最高收盘价并站回 C0
     - pullback（缩量回踩转阳，创业板默认）：仍在缩量蓄势区收阳站回 EMA7 且 EMA7 >= EMA21
     - combo（双买点融合）：上述任一买点触发即入选
     - auto（板块自适应，全局默认）：主板/科创板采用 breakout，创业板采用 pullback
"""
from __future__ import annotations

import numpy as np
import pandas as pd

VALID_N_ENTRY_MODES = ('auto', 'breakout', 'pullback', 'combo')


def resolve_n_entry_mode(entry_mode: str | None, board: str = 'main') -> str:
    mode = str(entry_mode or 'auto').strip().lower()
    if mode not in VALID_N_ENTRY_MODES or mode == 'auto':
        return 'pullback' if board == 'chinext' else 'breakout'
    return mode


class CNNWaveStrategy:
    """A 股分板块首板涨停基因 + 缩量回踩 N 字突破策略。"""

    def __init__(
        self,
        board: str = 'main',
        entry_mode: str = 'auto',
        rs_period: int = 63,
        min_pullback_days: int = 2,
        max_pullback_days: int = 10,
        shrink_vol_ratio: float = 0.60,
        gene_ret_min: float | None = None,
        avoid_limit_up_pct: float | None = None,
    ):
        self.board = str(board or 'main')
        self.entry_mode = resolve_n_entry_mode(entry_mode, self.board)
        self.rs_period = max(10, int(rs_period))
        self.min_pullback_days = max(1, int(min_pullback_days))
        self.max_pullback_days = max(self.min_pullback_days, int(max_pullback_days))
        self.shrink_vol_ratio = float(np.clip(shrink_vol_ratio, 0.20, 0.95))
        if gene_ret_min is None:
            self.gene_ret_min = 0.095 if self.board == 'main' else 0.140
        else:
            self.gene_ret_min = float(gene_ret_min)
        if avoid_limit_up_pct is None:
            self.avoid_limit_up_pct = 0.095 if self.board == 'main' else 0.190
        else:
            self.avoid_limit_up_pct = float(avoid_limit_up_pct)
        self._bench_close: pd.Series | None = None

    def set_benchmark(self, bench_close: pd.Series) -> None:
        self._bench_close = bench_close.astype(float).sort_index()

    def _compute_rs(self, close: pd.Series) -> np.ndarray:
        if self._bench_close is None or self._bench_close.empty:
            return np.zeros(len(close), dtype=float)
        bench = self._bench_close.reindex(close.index).ffill()
        stock_ret = close.pct_change(self.rs_period)
        bench_ret = bench.pct_change(self.rs_period)
        return (stock_ret - bench_ret).fillna(0.0).to_numpy(dtype=float)

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df[['open', 'high', 'low', 'close', 'volume']].copy()
        o = out['open'].astype(float).to_numpy()
        h = out['high'].astype(float).to_numpy()
        l = out['low'].astype(float).to_numpy()
        c = out['close'].astype(float).to_numpy()
        v = out['volume'].astype(float).to_numpy()
        n = len(out)

        close_s = pd.Series(c, index=out.index)
        vol_s = pd.Series(v, index=out.index)

        ema7 = close_s.ewm(span=7, adjust=False).mean().to_numpy()
        ema21 = close_s.ewm(span=21, adjust=False).mean().to_numpy()
        ma60 = close_s.rolling(60).mean().to_numpy()
        vol_ma20 = vol_s.rolling(20).mean().to_numpy()
        vol_ratio = np.where(vol_ma20 > 0, v / vol_ma20, 0.0)
        daily_ret = close_s.pct_change(1).fillna(0.0).to_numpy()
        rs_score = self._compute_rs(close_s)

        max_prior_20d_gain = 0.28 if self.board == 'main' else 0.38
        max_post_overshoot = 1.12 if self.board == 'main' else 1.18

        is_gene = np.zeros(n, dtype=bool)
        for k in range(60, n):
            if daily_ret[k] < self.gene_ret_min:
                continue
            prev_c = max(c[k - 1], 1e-6)
            if (h[k] - l[k]) / prev_c < 0.015:
                continue
            if vol_ratio[k] < 1.3:
                continue
            prior_20_ret = (c[k - 1] / c[k - 21] - 1.0) if (k >= 21 and c[k - 21] > 0) else 0.0
            if prior_20_ret > max_prior_20d_gain:
                continue
            if np.isnan(ma60[k]) or c[k] <= ma60[k] or c[k] <= ema21[k]:
                continue
            is_gene[k] = True

        signal = np.zeros(n, dtype=np.int8)
        gene_lag = np.zeros(n, dtype=np.int16)
        watch_lag = np.zeros(n, dtype=np.int16)
        rank_score = np.zeros(n, dtype=float)
        entry_tags = [''] * n

        # 记录处于「首板后 1~max_pullback_days 洗盘观察期且未跌破首板开盘价」的蓄势状态（纯展示辅助，不影响 signal）
        for t in range(61, n):
            if np.isnan(ma60[t]) or c[t] < ema21[t] * 0.98:
                continue
            k_s = max(60, t - self.max_pullback_days)
            for k in range(t - 1, k_s - 1, -1):
                if not is_gene[k]:
                    continue
                if np.min(c[k + 1 : t + 1]) < o[k]:
                    continue
                if np.max(c[k + 1 : t + 1]) > c[k] * max_post_overshoot:
                    continue
                watch_lag[t] = t - k
                break

        start_t = max(60 + self.min_pullback_days, 62)
        for t in range(start_t, n):
            if daily_ret[t] >= self.avoid_limit_up_pct or rs_score[t] <= 0:
                continue
            if np.isnan(ma60[t]) or c[t] < ema21[t] * 0.99 or ema7[t] < ema21[t] * 0.985:
                continue
            if c[t] <= o[t] or daily_ret[t] < 0.008:
                continue

            k_start = max(60, t - self.max_pullback_days)
            k_end = t - self.min_pullback_days
            if k_end < k_start:
                continue

            for k in range(k_end, k_start - 1, -1):
                if not is_gene[k]:
                    continue
                # 1) 回踩整理期所有收盘价守住基因板开盘价（主力建仓成本底线）
                if np.min(c[k + 1 : t + 1]) < o[k]:
                    continue
                # 2) 整理期未大幅连板透支（确保为首波洗盘）
                if np.max(c[k + 1 : t]) > c[k] * max_post_overshoot:
                    continue
                # 3) 确实经历过回调分歧
                if np.min(c[k + 1 : t]) >= np.max(c[k : t]) * 0.985:
                    continue

                min_v_inc = float(np.min(v[k + 1 : t + 1]))
                min_v_pre = float(np.min(v[k + 1 : t]))
                max_c_pre = float(np.max(c[k + 1 : t]))

                trig_pullback = (
                    min_v_inc <= v[k] * self.shrink_vol_ratio
                    and v[t] <= v[k] * 0.85
                    and c[t] <= c[k] * 1.05
                    and c[t] >= ema7[t]
                    and c[t] > c[t - 1]
                    and ema7[t] >= ema21[t]
                )
                trig_breakout = (
                    min_v_pre <= v[k] * min(0.95, self.shrink_vol_ratio + 0.05)
                    and c[t] >= max_c_pre
                    and c[t] >= c[k] * 0.99
                    and v[t] >= v[t - 1] * 1.15
                    and vol_ratio[t] >= 1.10
                    and c[t] >= ema7[t]
                )

                matched_tag = ''
                if self.entry_mode == 'breakout' and trig_breakout:
                    matched_tag = '放量反包'
                elif self.entry_mode == 'pullback' and trig_pullback:
                    matched_tag = '回踩转阳'
                elif self.entry_mode == 'combo' and (trig_breakout or trig_pullback):
                    matched_tag = '放量反包' if trig_breakout else '回踩转阳'

                if matched_tag:
                    shrink_deg = max(0.0, 1.0 - min_v_inc / max(v[k], 1.0))
                    bonus = 0.05 if trig_breakout else 0.0
                    signal[t] = 1
                    gene_lag[t] = t - k
                    rank_score[t] = float(rs_score[t]) + 0.15 * shrink_deg + bonus
                    entry_tags[t] = matched_tag
                    break

        out['ema7'] = ema7
        out['ema21'] = ema21
        out['ma60'] = ma60
        out['daily_ret'] = daily_ret
        out['vol_ratio'] = vol_ratio
        out['rs_score'] = rs_score
        out['is_gene'] = is_gene
        out['gene_lag'] = gene_lag
        out['watch_lag'] = watch_lag
        out['n_entry_tag'] = entry_tags
        out['rank_score'] = rank_score
        out['signal'] = signal
        return out
