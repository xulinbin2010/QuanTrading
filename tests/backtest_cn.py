"""A 股分板块回测 CLI 入口。

用法：
  uv run python -m tests.backtest_cn --board main --strategy cn_rs_momentum --period 1y
  uv run python -m tests.backtest_cn --board chinext --strategy cn_rotation --start 2025-01-01
  uv run python -m tests.backtest_cn --board star --strategy cn_rs_momentum --force-flat-bear
"""
from __future__ import annotations

import argparse

from core.cn_backtest import VALID_CN_STRATEGIES, run_cn_backtest
from core.cn_market import VALID_CN_BOARDS


def main():
    parser = argparse.ArgumentParser(description='A 股分板块策略回测')
    parser.add_argument('--board', default='main', choices=list(VALID_CN_BOARDS))
    parser.add_argument('--strategy', default='cn_rs_momentum', choices=list(VALID_CN_STRATEGIES))
    parser.add_argument('--period', default='1y')
    parser.add_argument('--start', default=None)
    parser.add_argument('--end', default=None)
    parser.add_argument('--cash', type=float, default=500_000.0)
    parser.add_argument('--no-regime', action='store_true', help='关闭大盘温度风控')
    parser.add_argument('--breadth-override', type=float, default=None, help='放宽结构性行情宽度门槛，如 0.55')
    parser.add_argument('--force-flat-bear', action='store_true')
    args = parser.parse_args()

    res = run_cn_backtest(
        board=args.board,
        strategy=args.strategy,
        period=args.period,
        start=args.start,
        end=args.end,
        initial_cash=args.cash,
        regime_enabled=not args.no_regime,
        breadth_override_pct=args.breadth_override,
        force_flat_in_bear=args.force_flat_bear,
    )
    s = res['summary']
    p = res['params']
    print('=' * 64)
    print(f"  A 股回测：{p['board_name']} | 策略：{p['strategy']} | 基准：{p['benchmark_name']}")
    print(f"  区间：{p['start']} ~ {p['end']} | 股票池：{p['universe_count']} 只")
    print('=' * 64)
    print(f"  初始资金      ¥{s['initial_cash']:>12,.0f}")
    print(f"  最终净值      ¥{s['final_equity']:>12,.0f}")
    print(f"  总收益率      {s['total_return']:>+12.1%}")
    print(f"  年化收益      {s['annual_return']:>+12.1%}")
    print(f"  基准收益      {s['bench_return']:>+12.1%} ({s['benchmark_name']})")
    print(f"  超额收益      {s['excess_return']:>+12.1%}")
    print(f"  最大回撤      {s['max_drawdown']:>+12.1%}")
    print(f"  Sharpe        {s['sharpe']:>12.2f}")
    print(f"  交易笔数      {s['total_trades']:>12} (胜率 {s['win_rate']:.1%})")
    print(f"  手续费+税     ¥{s['total_commission']:>12,.2f}")
    print(f"  涨停跳过/跌停顺延/停牌顺延: {s['limit_up_skipped']} / {s['limit_down_deferred']} / {s['suspended_deferred']}")
    print(f"  大盘温度天数 (强/震荡/弱): {s['bull_days']} / {s['neutral_days']} / {s['bear_days']}")
    print('=' * 64)


if __name__ == '__main__':
    main()
