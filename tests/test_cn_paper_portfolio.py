"""A 股策略实验室（分板块隔离、T+1、涨跌停顺延与 API）离线回归测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.cn_paper_db import CNPaperDatabase
from core.lab_db import LabDatabase
from web.api.lab import router as lab_router
from web.services import lab_svc


def _make_series(
    dates: pd.DatetimeIndex,
    base_price: float,
    daily_gain: float,
    volume: float = 2_000_000.0,
) -> pd.DataFrame:
    n = len(dates)
    closes = [base_price * ((1.0 + daily_gain) ** i) for i in range(n)]
    opens = [closes[0]] + [closes[i - 1] * 1.001 for i in range(1, n)]
    highs = [max(o, c) * 1.01 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.99 for o, c in zip(opens, closes)]
    vols = [volume] * n
    return pd.DataFrame(
        {'open': opens, 'high': highs, 'low': lows, 'close': closes, 'volume': vols},
        index=dates,
    )


class CNPaperPortfolioTests(unittest.TestCase):
    def _build_fixture(self):
        dates = pd.bdate_range('2026-06-01', periods=95)
        bench = _make_series(dates, 3800.0, 0.001, volume=1e9)

        s1 = _make_series(dates, 10.0, 0.0045, volume=1_000_000.0)
        s1.iloc[-20:, s1.columns.get_loc('volume')] = 2_500_000.0

        s2 = _make_series(dates, 150.0, 0.006, volume=1_000_000.0)
        s2.iloc[-20:, s2.columns.get_loc('volume')] = 3_000_000.0

        s3 = _make_series(dates, 20.0, 0.004, volume=1_000_000.0)
        s3.iloc[-20:-8, s3.columns.get_loc('volume')] = 2_500_000.0
        for idx in range(-6, 0):
            prev_c = float(s3.iloc[idx - 1]['close'])
            drop_c = prev_c * 0.94
            s3.iloc[idx] = [prev_c * 0.99, prev_c * 0.99, drop_c, drop_c, 2_000_000.0]

        s_cyb = _make_series(dates, 12.0, 0.008, volume=3_000_000.0)
        s_st = _make_series(dates, 8.0, 0.009, volume=3_000_000.0)

        data = {'600001': s1, '600002': s2, '600003': s3, '300001': s_cyb, '600999': s_st}
        names = {
            '600001': '浦发样例',
            '600002': '高价样例',
            '600003': '止损样例',
            '300001': '创业样例',
            '600999': '*ST样例',
        }
        return dates, bench, data, names

    def test_rs_momentum_step_idempotent_board_isolation_and_small_cash_lots(self):
        dates, bench, data, names = self._build_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            ldb = LabDatabase(os.path.join(tmp, 'cn_lab.db'))
            start_str = str(dates[-15].date())

            res = lab_svc.create_portfolio(
                name='A股主板测试',
                market='cn',
                strategy_id='cn_rs_momentum',
                universe='main',
                initial_cash=50000.0,
                start_date=start_str,
                params_override={'max_positions': 4, 'position_pct': 0.25},
                plugins={'cn_regime': {'bear_mode': 'off', 'force_flat_in_bear': False}},
                db=ldb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            pid = int(res['portfolio']['id'])
            self.assertEqual(res['warmup']['advanced_days'], 15)

            trades = ldb.get_trades(pid, limit=100)
            bought_syms = {t['symbol'] for t in trades if t['action'] == 'BUY'}
            self.assertNotIn('300001', bought_syms)
            self.assertNotIn('600999', bought_syms)
            self.assertNotIn('600002', bought_syms)
            self.assertIn('600001', bought_syms)
            for t in trades:
                self.assertEqual(t['shares'] % 100, 0)
                self.assertGreaterEqual(t['commission'], 5.0)

            res2 = lab_svc.step_portfolio(
                pid,
                db=ldb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            self.assertEqual(res2['advanced_days'], 0)
            self.assertEqual(res2['trades_executed'], 0)

            detail = lab_svc.get_portfolio_detail(
                pid,
                include_preview=True,
                db=ldb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            self.assertEqual(detail['portfolio']['universe'], 'main')
            self.assertEqual(detail['metrics']['initial_cash'], 50000.0)
            self.assertIsNotNone(detail['next_day_preview'])
            eq = lab_svc.get_equity_curve(pid, db=ldb)
            self.assertEqual(len(eq), 15)

    def test_limit_down_defers_sell_and_executes_next_day_with_t1(self):
        dates = pd.bdate_range('2026-06-01', periods=80)
        bench = _make_series(dates, 3800.0, 0.001, volume=1e9)
        s = _make_series(dates, 20.0, 0.001, volume=2_000_000.0)
        p_t3 = float(s.iloc[-4]['close'])
        p_t2 = round(p_t3 * 0.88, 2)
        s.iloc[-3] = [p_t3 * 0.98, p_t3 * 0.98, p_t2, p_t2, 2_000_000.0]
        p_ld = round(p_t2 * 0.90, 2)
        s.iloc[-2] = [p_ld, p_ld, p_ld, p_ld, 100_000.0]
        p_t0 = round(p_ld * 0.99, 2)
        s.iloc[-1] = [p_t0, p_t0 * 1.02, p_t0 * 0.98, p_t0 * 1.01, 2_000_000.0]

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'ld.db')
            pdb = CNPaperDatabase(db_path)
            pdb.reset_account(
                board='main',
                strategy='cn_rs_momentum',
                initial_cash=50000.0,
                max_positions=4,
                position_pct=0.25,
                regime_enabled=False,
                start_date=str(dates[-4].date()),
            )
            pdb.upsert_position(
                symbol='600010',
                name='跌停顺延样例',
                shares=500,
                avg_cost=p_t3,
                entry_date=str(dates[-6].date()),
                peak_price=p_t3,
                buy_commission=5.0,
            )
            pdb.update_account_state(cash=50000.0 - 500 * p_t3 - 5.0, last_run_date=str(dates[-3].date()))
            pdb.close()

            ldb = LabDatabase(db_path)
            ports = ldb.list_portfolios(market='cn')
            pid = int(ports[0]['id'])

            res_ld = lab_svc.step_portfolio(
                pid,
                db=ldb,
                preloaded_data={'600010': s.iloc[:-1]},
                preloaded_bench=bench.iloc[:-1],
                preloaded_names={'600010': '跌停顺延样例'},
            )
            self.assertEqual(res_ld['trades_executed'], 0)
            pos_after_ld = ldb.get_positions(pid)
            self.assertEqual(len(pos_after_ld), 1)
            self.assertEqual(pos_after_ld[0]['pending_exit_reason'], '硬止损')

            res_ok = lab_svc.step_portfolio(
                pid,
                db=ldb,
                preloaded_data={'600010': s},
                preloaded_bench=bench,
                preloaded_names={'600010': '跌停顺延样例'},
            )
            self.assertEqual(res_ok['trades_executed'], 1)
            self.assertEqual(ldb.get_positions(pid), [])
            sells = [t for t in ldb.get_trades(pid) if t['action'] == 'SELL']
            self.assertEqual(len(sells), 1)
            self.assertEqual(sells[0]['trade_date'], str(dates[-1].date()))
            self.assertEqual(sells[0]['reason'], '硬止损')

    def test_cn_rotation_strategy_and_bear_regime_blocks_buys(self):
        dates = pd.bdate_range('2026-06-01', periods=95)
        bench = _make_series(dates, 4200.0, 0.0005, volume=1e9)
        for idx in range(-22, 0):
            prev_c = float(bench.iloc[idx - 1]['close'])
            c = prev_c * 0.992
            bench.iloc[idx] = [prev_c, prev_c, c, c, 1e9]

        s1 = _make_series(dates, 15.0, 0.004, volume=2_000_000.0)
        with tempfile.TemporaryDirectory() as tmp:
            ldb = LabDatabase(os.path.join(tmp, 'rot.db'))
            res = lab_svc.create_portfolio(
                name='轮动熊市测试',
                market='cn',
                strategy_id='cn_rotation',
                universe='main',
                initial_cash=50000.0,
                start_date=str(dates[-6].date()),
                params_override={'max_positions': 4, 'position_pct': 0.25, 'rebalance_days': 5},
                plugins={'cn_regime': {'bear_mode': 'strict_zero', 'force_flat_in_bear': False}},
                db=ldb,
                preloaded_data={'600001': s1},
                preloaded_bench=bench,
                preloaded_names={'600001': '轮动样例'},
            )
            pid = int(res['portfolio']['id'])
            self.assertEqual(ldb.get_positions(pid), [])
            detail = lab_svc.get_portfolio_detail(
                pid,
                db=ldb,
                preloaded_data={'600001': s1},
                preloaded_bench=bench,
                preloaded_names={'600001': '轮动样例'},
            )
            self.assertEqual(detail['regime']['state'], 'bear')
            self.assertFalse(detail['next_day_preview']['allow_new'])

    def test_lab_api_routes_and_zero_ib_insync(self):
        app = FastAPI()
        app.include_router(lab_router)
        client = TestClient(app)

        fake_detail = {'portfolio': {'id': 1, 'market': 'cn', 'initial_cash': 50000.0}, 'positions': [], 'metrics': {}}
        with patch.object(lab_svc, 'get_portfolio_detail', return_value=fake_detail), \
             patch.object(lab_svc, 'get_equity_curve', return_value=[]), \
             patch.object(lab_svc, 'get_trades', return_value=[]), \
             patch.object(lab_svc, 'step_portfolio', return_value={'advanced_days': 0, 'trades_executed': 0}):
            r1 = client.get('/api/lab/portfolios/1')
            self.assertEqual(r1.status_code, 200)
            r2 = client.get('/api/lab/portfolios/1/equity')
            self.assertEqual(r2.status_code, 200)
            r3 = client.get('/api/lab/portfolios/1/trades')
            self.assertEqual(r3.status_code, 200)
            r4 = client.post('/api/lab/portfolios/1/step')
            self.assertEqual(r4.status_code, 200)

        proc = subprocess.run(
            [
                sys.executable, '-c',
                'import sys, core.lab_db, web.services.lab_svc, web.api.lab, web.api.cn; '
                'assert "ib_insync" not in sys.modules',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == '__main__':
    unittest.main()
