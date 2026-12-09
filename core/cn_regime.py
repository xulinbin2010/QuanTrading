"""A 股分板块三级大盘温度计算（零前瞻）。

A 股无 VIX 指标，采用对应板块基准指数趋势 + 板块内市场宽度合成大盘温度 [-1, +1]：
  1. 基准趋势分 [-0.5, +0.5]：
     - close > MA20  (+0.25 / -0.25)
     - close > MA60  (+0.25 / -0.25)
     - MA20 > MA60   (+0.25 / -0.25)
     - MA20 5日向上  (+0.25 / -0.25)
     以上 4 项均分后 ×0.5，总范围 [-0.5, +0.5]。
  2. 市场宽度分 [-0.5, +0.5]：
     - 板块内站上 MA60 的股票比例 breadth ∈ [0, 1]
     - breadth_score = clip(breadth - 0.5, -0.5, +0.5)
  3. 急跌熔断：
     - 基准 20 日涨幅 <= bear_brake_pct（主板默认 -8%，双创默认 -10%）

三级状态：
  - bull（强市）：未熔断 且 score >= 0.25  → 满额仓位槽、正常移动止盈
  - neutral（震荡）：未熔断 且 -0.15 <= score < 0.25 → 仓位减半（至少 2 槽）、收紧止盈回撤 ×0.75
  - bear（弱市/熔断）：触发熔断 或 score < -0.15 → 禁止新开仓（若开启 force_flat_in_bear 则次日清仓）
"""
from __future__ import annotations

import pandas as pd

BULL_THRESHOLD = 0.25
BEAR_THRESHOLD = -0.15

_STATE_LABELS = {
    'bull': '强市进攻',
    'neutral': '震荡防守',
    'bear': '弱市避险',
}


def regime_label(state: str) -> str:
    return _STATE_LABELS.get(state, '震荡防守')


def compute_cn_regime_series(
    bench_close: pd.Series,
    breadth_series: pd.Series | None = None,
    bear_brake_pct: float = -0.08,
    breadth_override_pct: float | None = None,
) -> pd.DataFrame:
    """计算逐日大盘温度 DataFrame（index 与 bench_close 对齐）。"""
    if bench_close is None or bench_close.empty:
        return pd.DataFrame(columns=['score', 'state', 'brake', 'breadth', 'bench_ret_20d', 'ma20', 'ma60'])

    close = bench_close.astype(float).sort_index()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    ma20_slope = ma20 - ma20.shift(5)
    ret_20d = close.pct_change(20)

    c1 = (close > ma20).astype(float) * 2.0 - 1.0
    c2 = (close > ma60).astype(float) * 2.0 - 1.0
    c3 = (ma20 > ma60).astype(float) * 2.0 - 1.0
    c4 = (ma20_slope > 0).astype(float) * 2.0 - 1.0

    # 数据不足 60 日时按已有项平滑，避免首月全是 NaN
    trend_score = ((c1.fillna(0.0) + c2.fillna(0.0) + c3.fillna(0.0) + c4.fillna(0.0)) / 4.0) * 0.5

    if breadth_series is not None and not breadth_series.empty:
        breadth_al = breadth_series.reindex(close.index).ffill().fillna(0.5)
    else:
        breadth_al = pd.Series(0.5, index=close.index)
    breadth_score = (breadth_al - 0.5).clip(-0.5, 0.5)

    score = (trend_score + breadth_score).clip(-1.0, 1.0)
    brake = (ret_20d <= bear_brake_pct).fillna(False)

    states: list[str] = []
    for dt in close.index:
        sc = float(score.loc[dt])
        bk = bool(brake.loc[dt])
        br = float(breadth_al.loc[dt])
        if bk:
            states.append('bear')
        elif sc < BEAR_THRESHOLD:
            if breadth_override_pct is not None and br >= float(breadth_override_pct):
                states.append('neutral')
            else:
                states.append('bear')
        elif sc >= BULL_THRESHOLD:
            states.append('bull')
        else:
            states.append('neutral')

    return pd.DataFrame(
        {
            'score': score.round(4),
            'state': states,
            'brake': brake,
            'breadth': breadth_al.round(4),
            'bench_ret_20d': ret_20d.round(4),
            'ma20': ma20.round(2),
            'ma60': ma60.round(2),
        },
        index=close.index,
    )


def effective_regime_limits(
    state: str,
    base_max_positions: int,
    base_trail_pct: float,
) -> tuple[int, float, bool]:
    """根据大盘温度返回 (有效最大持仓数, 有效移动止盈回撤阈值, 是否允许开新仓)。"""
    if state == 'bear':
        return 0, base_trail_pct * 0.65, False
    if state == 'neutral':
        eff_pos = max(2, base_max_positions // 2) if base_max_positions >= 2 else base_max_positions
        return eff_pos, base_trail_pct * 0.75, True
    return base_max_positions, base_trail_pct, True


def latest_cn_regime_snapshot(
    bench_close: pd.Series,
    breadth_series: pd.Series | None,
    bench_name: str,
    bear_brake_pct: float = -0.08,
) -> dict:
    """生成最新交易日的大盘温度摘要（供选股扫描页横幅使用）。"""
    df = compute_cn_regime_series(bench_close, breadth_series, bear_brake_pct=bear_brake_pct)
    if df.empty:
        return {
            'available': False,
            'bench_name': bench_name,
            'state': 'neutral',
            'label': regime_label('neutral'),
            'score': 0.0,
        }
    last = df.iloc[-1]
    state = str(last['state'])
    return {
        'available': True,
        'as_of': str(pd.Timestamp(df.index[-1]).date()),
        'bench_name': bench_name,
        'bench_close': round(float(bench_close.iloc[-1]), 2),
        'ma20': float(last['ma20']) if pd.notna(last['ma20']) else None,
        'ma60': float(last['ma60']) if pd.notna(last['ma60']) else None,
        'bench_ret_20d': float(last['bench_ret_20d']) if pd.notna(last['bench_ret_20d']) else None,
        'breadth_pct': float(last['breadth']) if pd.notna(last['breadth']) else None,
        'brake': bool(last['brake']),
        'score': round(float(last['score']), 3),
        'state': state,
        'label': regime_label(state),
    }
