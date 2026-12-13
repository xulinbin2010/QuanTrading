"""架构防线与设计模式不变量单测（Batch 2 / P1）。"""
from __future__ import annotations

import ast
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import config
from core.engine.params import cn_board_defaults, us_default, us_live_defaults
from core.engine.plugins import (
    CNRotationPlugin,
    USSimpleEMAExitPlugin,
)
from core.engine.types import MarketContext, PortfolioState, PositionState, RegimeDecision
from core.io_utils import atomic_write_json, atomic_write_parquet

_ROOT = Path(__file__).resolve().parents[1]


def _collect_imports(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def _make_ctx(
    market: str,
    universe: str,
    dates: pd.DatetimeIndex,
    stock_data: dict[str, pd.DataFrame],
    bench_df: pd.DataFrame,
    *,
    bench_symbol: str = 'SPY',
    bench_name: str = 'SPY',
    names: dict[str, str] | None = None,
) -> MarketContext:
    empty_s = pd.Series(dtype=float)
    return MarketContext(
        market=market,
        universe=universe,
        all_dates=list(dates),
        stock_data=stock_data,
        tradable_pool=stock_data,
        bench_symbol=bench_symbol,
        bench_name=bench_name,
        bench_df=bench_df,
        bench_close=bench_df['close'],
        atr_series={},
        ema21_series={},
        vix_close=empty_s,
        breadth_series=empty_s,
        mss_series=empty_s,
        spy_rolling_ret=empty_s,
        spy_252d_dd=empty_s,
        cn_regime_df=None,
        names=names or {},
        sector_map={},
        industry_map={},
        info_map={},
    )


class ArchitectureLayeringTests(unittest.TestCase):
    def test_core_and_strategies_never_import_web_or_tests(self):
        violations: list[str] = []
        for pkg in ('core', 'strategies'):
            for py_file in sorted((_ROOT / pkg).rglob('*.py')):
                for mod in _collect_imports(py_file):
                    top = mod.split('.')[0]
                    if top in ('web', 'tests'):
                        violations.append(f'{py_file.relative_to(_ROOT)} -> {mod}')
        self.assertEqual(violations, [], f'发现反向分层依赖: {violations}')

    def test_web_never_imports_tests(self):
        violations: list[str] = []
        for py_file in sorted((_ROOT / 'web').rglob('*.py')):
            for mod in _collect_imports(py_file):
                if mod.split('.')[0] == 'tests':
                    violations.append(f'{py_file.relative_to(_ROOT)} -> {mod}')
        self.assertEqual(violations, [], f'web 层禁止导入 tests: {violations}')

    def test_us_param_defaults_match_config_ssot(self):
        self.assertEqual(us_default('max_positions'), config._DEFAULTS['MAX_POSITIONS'][0])
        self.assertEqual(us_default('stop_loss_pct'), config._DEFAULTS['STOP_LOSS_PCT'][0])
        self.assertEqual(us_default('target_risk_per_pos'), config._DEFAULTS['TARGET_RISK_PER_POS'][0])
        self.assertEqual(us_default('max_entry_slippage'), config._DEFAULTS['MAX_ENTRY_SLIPPAGE'][0])
        self.assertEqual(us_default('fund_max_de'), config._DEFAULTS['FUND_MAX_DE'][0])
        live = us_live_defaults()
        self.assertIn('max_positions', live)
        self.assertIn('stop_loss_pct', live)
        cn_d = cn_board_defaults('main')
        self.assertEqual(cn_d['board'], 'main')
        self.assertIn('stop_loss_pct', cn_d)

    def test_regime_decision_is_frozen_and_cn_rotation_caches_per_day(self):
        reg = RegimeDecision(state='bull', score=0.8, allow_new=True, eff_max_pos=6)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            reg.eff_max_pos = 2  # type: ignore[misc]

        dates = pd.bdate_range('2026-01-02', periods=40)
        df = pd.DataFrame(
            {
                'open': np.linspace(10, 14, 40),
                'high': np.linspace(10.5, 14.5, 40),
                'low': np.linspace(9.5, 13.5, 40),
                'close': np.linspace(10, 14, 40),
                'volume': np.full(40, 1_000_000.0),
            },
            index=dates,
        )
        ctx = _make_ctx(
            'cn',
            'main',
            dates,
            {'600001': df, '600002': df},
            df,
            bench_symbol='HS300',
            bench_name='HS300',
            names={'600001': 'A股一', '600002': 'A股二'},
        )
        state = PortfolioState(cash=100_000.0, eval_day_counter=10)
        plugin = CNRotationPlugin()
        prepared: dict = {}
        params = {'rebalance_days': 10, 'rotation_top_n': 2, 'max_positions': 2}

        adjusted = plugin.adjust_regime(reg, params, state=state)
        self.assertEqual(adjusted.eff_max_pos, 2)
        self.assertIsNone(adjusted.block_reason)

        non_rebal = plugin.adjust_regime(reg, params, state=PortfolioState(cash=100_000.0, eval_day_counter=3))
        self.assertIn('非轮动调仓日', non_rebal.block_reason or '')

        fake_ranked = [{'symbol': '600001', 'name': 'A股一', 'close': 14.0, 'composite': 80.0, 'near_limit_up': False}]
        with patch('core.engine.plugins.compute_rotation_scores', return_value=fake_ranked) as mocked:
            plugin.extra_sells(dates[-1], state, adjusted, ctx, prepared, params)
            buys = plugin.select_buys(dates[-1], state, adjusted, ctx, prepared, params)
            # 同一调仓日 extra_sells + select_buys 仅应计算一次横截面轮动分
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual([b.symbol for b in buys], ['600001'])

    def test_us_simple_ema_exit_lazily_computes_ema21(self):
        dates = pd.bdate_range('2026-01-02', periods=30)
        closes = np.concatenate([np.full(28, 100.0), np.array([92.0, 91.0])])
        df = pd.DataFrame(
            {
                'open': closes,
                'high': closes * 1.01,
                'low': closes * 0.99,
                'close': closes,
                'volume': np.full(30, 1_000_000.0),
            },
            index=dates,
        )
        ctx = _make_ctx('us', 'sp500', dates, {'AAPL': df}, df)
        state = PortfolioState(
            cash=50_000.0,
            positions={
                ('AAPL', 'main'): PositionState(
                    symbol='AAPL',
                    shares=100,
                    avg_cost=100.0,
                    entry_date=str(dates[0].date()),
                    peak_price=100.0,
                )
            },
        )
        plugin = USSimpleEMAExitPlugin()
        sells = plugin.check_exits(
            dates[-1],
            state,
            RegimeDecision(),
            ctx,
            {},
            {'stop_loss_pct': -0.25},
            {},
        )
        self.assertEqual(sells.get('AAPL'), '跌破EMA21两日')
        self.assertIn('AAPL', ctx.ema21_series)

    def test_atomic_io_utils_write_cleanly_without_leftover_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / 'sub' / 'cache.json'
            atomic_write_json(jpath, {'ok': True, 'n': 42}, indent=2)
            self.assertEqual(json.loads(jpath.read_text(encoding='utf-8')), {'ok': True, 'n': 42})

            ppath = Path(tmp) / 'sub' / 'bars.parquet'
            df = pd.DataFrame({'close': [10.0, 11.0]}, index=pd.bdate_range('2026-01-02', periods=2))
            atomic_write_parquet(ppath, df)
            loaded = pd.read_parquet(ppath)
            self.assertEqual(len(loaded), 2)

            tmp_files = list((Path(tmp) / 'sub').glob('*.tmp'))
            self.assertEqual(tmp_files, [])

    def test_scheduler_preview_cron_returns_times(self):
        from web.services.scheduler_svc import preview_cron

        res = preview_cron('0 7 * * 2-6', count=3, tz='Asia/Shanghai')
        self.assertNotIn('error', res)
        self.assertEqual(len(res['times']), 3)


if __name__ == '__main__':
    unittest.main()
