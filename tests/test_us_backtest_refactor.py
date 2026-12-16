"""美股策略回测重构离线单元测试（分年度/分季度表、预热去平线、纯本地执行、历史管理、Walk-Forward 清理）。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests import backtest_rs
from web.services import backtest_svc


def _make_ohlcv(closes: list[float], index: pd.DatetimeIndex, vol: float = 1_500_000.0) -> pd.DataFrame:
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            'open': c * 0.999,
            'high': c * 1.01,
            'low': c * 0.99,
            'close': c,
            'volume': np.full(len(c), vol, dtype=float),
        },
        index=index,
    )


class TestPeriodBreakdown(unittest.TestCase):
    def test_multi_year_compounding_and_summary(self):
        # 2024: 100k -> 120k (+20%), SPY 100k -> 110k (+10%)
        # 2025: 120k -> 108k (-10%), SPY 110k -> 121k (+10%)
        d24 = pd.bdate_range('2024-01-02', periods=20)
        d25 = pd.bdate_range('2025-01-02', periods=20)
        eq24 = np.linspace(100_000.0, 120_000.0, 20)
        spy24 = np.linspace(100_000.0, 110_000.0, 20)
        eq25 = np.linspace(119_000.0, 108_000.0, 20)
        spy25 = np.linspace(111_000.0, 121_000.0, 20)

        curve = [
            {'date': str(d.date()), 'equity': float(e), 'spy_equity': float(s)}
            for d, e, s in zip(list(d24) + list(d25), list(eq24) + list(eq25), list(spy24) + list(spy25))
        ]
        trades = [
            {'symbol': 'NVDA', 'exit_date': str(d24[10].date()), 'pnl': 5000.0},
            {'symbol': 'AAPL', 'exit_date': str(d25[5].date()), 'pnl': -2000.0},
        ]

        bd = backtest_rs.compute_period_breakdown(curve, trades, initial_cash=100_000.0)
        self.assertEqual(bd['granularity'], 'year')
        self.assertEqual([r['label'] for r in bd['rows']], ['2024', '2025'])

        r24, r25 = bd['rows']
        self.assertAlmostEqual(r24['strategy_return'], 0.20, places=5)
        self.assertAlmostEqual(r24['spy_return'], 0.10, places=5)
        self.assertAlmostEqual(r24['excess_return'], 0.10, places=5)
        self.assertEqual(r24['trades'], 1)
        self.assertEqual(r24['win_rate'], 1.0)

        self.assertAlmostEqual(r25['strategy_return'], -0.10, places=5)
        self.assertAlmostEqual(r25['spy_return'], 0.10, places=5)
        self.assertAlmostEqual(r25['excess_return'], -0.20, places=5)
        self.assertEqual(r25['trades'], 1)
        self.assertEqual(r25['win_rate'], 0.0)
        self.assertLess(r25['max_drawdown'], 0.0)

        # 复利连续性验证：(1 + r24)*(1 + r25) - 1 == 108000 / 100000 - 1
        compounded = (1 + r24['strategy_return']) * (1 + r25['strategy_return']) - 1
        self.assertAlmostEqual(compounded, 0.08, places=5)

        s = bd['summary']
        self.assertEqual(s['total_periods'], 2)
        self.assertEqual(s['positive_return_count'], 1)
        self.assertEqual(s['beat_bench_count'], 1)
        self.assertEqual(s['best_period'], '2024')
        self.assertEqual(s['worst_period'], '2025')

    def test_single_year_switches_to_quarter(self):
        dates = pd.bdate_range('2025-02-03', '2025-08-29')
        eq = np.linspace(100_000.0, 115_000.0, len(dates))
        spy = np.linspace(100_000.0, 108_000.0, len(dates))
        curve = [{'date': str(d.date()), 'equity': float(e), 'spy_equity': float(s)} for d, e, s in zip(dates, eq, spy)]
        bd = backtest_rs.compute_period_breakdown(curve, [], initial_cash=100_000.0)
        self.assertEqual(bd['granularity'], 'quarter')
        self.assertEqual([r['label'] for r in bd['rows']], ['2025-Q1', '2025-Q2', '2025-Q3'])


class TestRunBacktestRefactor(unittest.TestCase):
    def test_no_warmup_flatline_and_custom_params(self):
        idx = pd.bdate_range('2024-01-02', periods=280)
        spy_df = _make_ohlcv(np.linspace(400.0, 460.0, 280).tolist(), idx, vol=5_000_000.0)
        vix_df = _make_ohlcv(np.full(280, 16.0).tolist(), idx, vol=1_000_000.0)
        nvda_closes = np.linspace(100.0, 180.0, 280)
        nvda_df = _make_ohlcv(nvda_closes.tolist(), idx, vol=3_000_000.0)

        preloaded = {'SPY': spy_df, '^VIX': vix_df, 'NVDA': nvda_df}
        info = {'NVDA': {'sector': 'Technology', 'industry': 'Semiconductors', 'market_cap_b': 2500.0}}
        start_str = str(idx[220].date())
        end_str = str(idx[-1].date())

        with patch.object(backtest_rs, 'get_tickers', return_value=['NVDA']):
            res = backtest_rs.run_backtest(
                start=start_str,
                end=end_str,
                universe='sp500+ndx',
                top=5,
                initial_cash=80_000.0,
                position_pct=0.20,
                exit_mode='simple',
                preloaded_data=preloaded,
                preloaded_info=info,
            )

        self.assertEqual(res['summary']['initial_cash'], 80_000.0)
        self.assertEqual(res['summary']['exit_mode'], 'simple')
        self.assertAlmostEqual(res['summary']['position_pct'], 0.20, places=4)
        # 净值曲线必须严格从 bt_start 开始，不包含预热期平线
        self.assertEqual(res['equity_curve'][0]['date'], res['summary']['bt_start'])
        self.assertEqual(len(res['equity_curve']), 280 - 220)
        self.assertIn('period_breakdown', res)
        self.assertGreaterEqual(len(res['period_breakdown']['rows']), 1)


class TestBacktestServiceAndRoutes(unittest.TestCase):
    def test_legacy_result_backfill_and_history_deletion(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_id = 'legacy-task-1'
            running_id = 'running-task-2'
            legacy_payload = {
                'task_id': legacy_id,
                'status': 'completed',
                'created_at': '2026-01-01 10:00:00',
                'params': {'universe': 'sp500+ndx', 'top': 8},
                'result': {
                    'summary': {
                        'initial_cash': 100000.0,
                        'total_return': 0.12,
                        'excess_return': 0.04,
                        'max_drawdown': -0.05,
                        'sharpe': 1.2,
                        'bt_start': '2025-01-02',
                        'bt_end': '2025-06-30',
                    },
                    'equity_curve': [
                        {'date': '2024-06-03', 'equity': 100000.0, 'spy_equity': 100000.0},
                        {'date': '2025-01-02', 'equity': 100000.0, 'spy_equity': 100000.0},
                        {'date': '2025-03-31', 'equity': 106000.0, 'spy_equity': 103000.0},
                        {'date': '2025-06-30', 'equity': 112000.0, 'spy_equity': 108000.0},
                    ],
                    'trades': [],
                    'open_positions': [],
                },
            }
            legacy_path = os.path.join(tmpdir, f'{legacy_id}.json')
            with open(legacy_path, 'w', encoding='utf-8') as f:
                json.dump(legacy_payload, f)

            with patch.object(backtest_svc, '_RESULTS_DIR', tmpdir), \
                 patch.object(backtest_svc, '_tasks', {
                     running_id: {
                         'status': 'running',
                         'progress': 0.2,
                         'result': None,
                         'error': None,
                         'created_at': '2026-01-02 10:00:00',
                         'params': {'universe': 'sp500'},
                     }
                 }), \
                 patch.object(backtest_svc, '_history_loaded', False):
                res = backtest_svc.get_result(legacy_id)
                self.assertIsNotNone(res)
                # 旧记录预热平线已被自动裁剪，且自动补算 period_breakdown
                self.assertEqual(res['equity_curve'][0]['date'], '2025-01-02')
                self.assertEqual(res['period_breakdown']['granularity'], 'quarter')

                # 不允许删除运行中的任务
                self.assertFalse(backtest_svc.delete_history_item(running_id))
                # 可以删除已完成记录（内存 + 磁盘同步删除）
                self.assertTrue(backtest_svc.delete_history_item(legacy_id))
                self.assertFalse(os.path.exists(legacy_path))

                # clear_history 保护运行中任务
                backtest_svc._tasks['done-3'] = {
                    'status': 'completed', 'progress': 1.0, 'result': {}, 'error': None,
                    'created_at': '2026-01-03 10:00:00', 'params': {},
                }
                deleted_n = backtest_svc.clear_history()
                self.assertEqual(deleted_n, 1)
                self.assertIn(running_id, backtest_svc._tasks)

    def test_walk_forward_removed(self):
        from web.api.backtest import router
        paths = {route.path for route in router.routes}
        self.assertNotIn('/api/backtest/walk-forward', paths)
        self.assertFalse(hasattr(backtest_svc, 'submit_walk_forward'))
        self.assertFalse(os.path.exists('tests/walk_forward.py'))

    def test_backtest_api_rejects_single_us_universe(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from web.api.backtest import router

        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        for bad_u in ('sp500', 'nasdaq100', 'ndx'):
            resp = client.post('/api/backtest/run', json={'period': '1y', 'universe': bad_u, 'top_n': 6})
            self.assertEqual(resp.status_code, 400)


if __name__ == '__main__':
    unittest.main()
