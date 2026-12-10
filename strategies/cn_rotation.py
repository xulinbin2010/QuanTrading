"""A 股周期动能轮动打分引擎（零前瞻）。

在任一截面 eval_date 上严格截断 <= eval_date 的序列，计算：
  - rs_5d / rs_20d / rs_60d：相对板块基准的超额收益
  - vol_ratio：近 3 日均量 / 20 日均量
  - trend_r2：近 20 日对数收盘价线性回归 R² × 方向符号
合成 [0, 10] 横截面 z-score 综合得分 composite，按降序返回。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _pct_change(series: pd.Series, n: int) -> float | None:
    if series is None or len(series) <= n:
        return None
    cur = float(series.iloc[-1])  # noqa: lookahead (调用方已按 eval_date 截断序列)
    prev = float(series.iloc[-1 - n])
    if prev <= 0 or cur <= 0:
        return None
    return cur / prev - 1.0


def _trend_r2(close: pd.Series, window: int = 20) -> float:
    if len(close) < window:
        return 0.0
    sub = close.iloc[-window:].astype(float).values
    if np.any(sub <= 0):
        return 0.0
    y = np.log(sub)
    x = np.arange(len(y), dtype=float)
    x_mean = x.mean()
    y_mean = y.mean()
    ss_xx = np.sum((x - x_mean) ** 2)
    if ss_xx <= 0:
        return 0.0
    slope = np.sum((x - x_mean) * (y - y_mean)) / ss_xx
    y_hat = y_mean + slope * (x - x_mean)
    ss_tot = np.sum((y - y_mean) ** 2)
    if ss_tot <= 1e-12:
        return 0.0
    ss_res = np.sum((y - y_hat) ** 2)
    r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
    return float(r2 if slope >= 0 else -r2)


def _zscore_to_0_10(values: list[float | None]) -> list[float]:
    valid = [v for v in values if v is not None and np.isfinite(v)]
    if len(valid) < 2:
        return [5.0 for _ in values]
    arr = np.array(valid, dtype=float)
    mean = float(arr.mean())
    std = float(arr.std())
    if std <= 1e-12:
        return [5.0 for _ in values]
    out: list[float] = []
    for v in values:
        if v is None or not np.isfinite(v):
            out.append(5.0)
        else:
            z = max(-2.5, min(2.5, (float(v) - mean) / std))
            out.append((z + 2.5) / 5.0 * 10.0)
    return out


def compute_rotation_scores(
    stock_data: dict[str, pd.DataFrame],
    bench_close: pd.Series,
    eval_date: pd.Timestamp,
    avoid_limit_up_pct: float = 0.095,
    names: dict[str, str] | None = None,
) -> list[dict]:
    """在 eval_date 截面上计算所有候选股的周期动能轮动评分（零前瞻）。"""
    bench_cut = bench_close.loc[:eval_date]
    if len(bench_cut) < 62:
        return []
    b5 = _pct_change(bench_cut, 5) or 0.0
    b20 = _pct_change(bench_cut, 20) or 0.0
    b60 = _pct_change(bench_cut, 60) or 0.0

    rows: list[dict] = []
    for code, df in stock_data.items():
        if eval_date not in df.index:
            continue
        sub = df.loc[:eval_date]
        if len(sub) < 62:
            continue
        close = sub['close'].astype(float)
        vol = sub['volume'].astype(float)
        r1 = _pct_change(close, 1)
        r5 = _pct_change(close, 5)
        r20 = _pct_change(close, 20)
        r60 = _pct_change(close, 60)
        if r20 is None or r60 is None:
            continue
        v3 = float(vol.iloc[-3:].mean())
        v20 = float(vol.iloc[-20:].mean())
        vol_ratio = (v3 / v20) if v20 > 0 else 1.0
        tr2 = _trend_r2(close, window=20)
        rs_5d = (r5 - b5) if r5 is not None else 0.0
        rs_20d = r20 - b20
        rs_60d = r60 - b60
        rows.append({
            'symbol': code,
            'name': (names or {}).get(code, code),
            'close': round(float(close.iloc[-1]), 2),  # noqa: lookahead (sub 已按 eval_date 截断)
            'daily_ret': round(float(r1 or 0.0), 4),
            'rs_5d': round(float(rs_5d), 4),
            'rs_20d': round(float(rs_20d), 4),
            'rs_60d': round(float(rs_60d), 4),
            'vol_ratio': round(float(vol_ratio), 2),
            'trend_r2': round(float(tr2), 3),
            'near_limit_up': bool((r1 or 0.0) >= avoid_limit_up_pct),
        })

    if not rows:
        return []

    z20 = _zscore_to_0_10([r['rs_20d'] for r in rows])
    z60 = _zscore_to_0_10([r['rs_60d'] for r in rows])
    z5 = _zscore_to_0_10([r['rs_5d'] for r in rows])
    zr2 = _zscore_to_0_10([r['trend_r2'] for r in rows])
    zvol = _zscore_to_0_10([r['vol_ratio'] for r in rows])

    for i, r in enumerate(rows):
        comp = 0.30 * z20[i] + 0.25 * z60[i] + 0.15 * z5[i] + 0.15 * zr2[i] + 0.15 * zvol[i]
        r['composite'] = round(float(comp), 2)

    rows.sort(key=lambda x: x['composite'], reverse=True)
    return rows
