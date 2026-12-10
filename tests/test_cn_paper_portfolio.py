"""A 股本地模拟盘（当前持仓）核心引擎、持久化与 API 离线回归测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.cn_paper_db import CNPaperDatabase
from web.api.cn import router as cn_router
from web.services import cn_paper_portfolio_svc as svc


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

        # 600001：强势突破股，后半段稳定上涨，价格 ~15 元（5 万元 25% 单仓可买 800 股）
        s1 = _make_series(dates, 10.0, 0.0045, volume=1_000_000.0)
        s1.iloc[-20:, s1.columns.get_loc('volume')] = 2_500_000.0

        # 600002：高价股 ~200 元（单手 20,000 元 > 50,000 * 25% = 12,500，应自动买不起跳过）
        s2 = _make_series(dates, 150.0, 0.006, volume=1_000_000.0)
        s2.iloc[-20:, s2.columns.get_loc('volume')] = 3_000_000.0

        # 600003：中等价格股 ~25 元，先强后跌触发硬止损
        s3 = _make_series(dates, 20.0, 0.004, volume=1_000_000.0)
        s3.iloc[-20:-8, s3.columns.get_loc('volume')] = 2_500_000.0
        # 倒数第 5 天暴跌 10% 触发硬止损
        for idx in range(-6, 0):
            prev_c = float(s3.iloc[idx - 1]['close'])
            drop_c = prev_c * 0.94
            s3.iloc[idx] = [prev_c * 0.99, prev_c * 0.99, drop_c, drop_c, 2_000_000.0]

        # 300001：创业板股票（主板模拟盘必须严格隔离，绝不买入）
        s_cyb = _make_series(dates, 12.0, 0.008, volume=3_000_000.0)

        # 600999：ST 股（必须严格剔除）
        s_st = _make_series(dates, 8.0, 0.009, volume=3_000_000.0)

        data = {
            '600001': s1,
            '600002': s2,
            '600003': s3,
            '300001': s_cyb,
            '600999': s_st,
        }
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
            pdb = CNPaperDatabase(os.path.join(tmp, 'cn_paper.db'))
            start_str = str(dates[-15].date())

            res = svc.reset_portfolio(
                board='main',
                strategy='cn_rs_momentum',
                initial_cash=50000.0,
                max_positions=4,
                position_pct=0.25,
                regime_enabled=False,
                start_date=start_str,
                auto_backfill=True,
                db=pdb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            self.assertEqual(res['step']['days_processed'], 15)

            trades = pdb.get_trades(limit=100)
            bought_syms = {t['symbol'] for t in trades if t['action'] == 'BUY'}
            # 必须严格隔离创业板与 ST 股
            self.assertNotIn('300001', bought_syms)
            self.assertNotIn('600999', bought_syms)
            # 600002 单手超 2 万元 > 5 万 × 25%，应买不起被跳过
            self.assertNotIn('600002', bought_syms)
            # 600001 应成功整手买入，且每股数为 100 整数倍、佣金至少 ¥5
            self.assertIn('600001', bought_syms)
            for t in trades:
                self.assertEqual(t['shares'] % 100, 0)
                self.assertGreaterEqual(t['commission'], 5.0)

            # 再次推进应完全幂等（0 天、0 笔成交）
            res2 = svc.step_to_latest(
                db=pdb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            self.assertEqual(res2['days_processed'], 0)
            self.assertEqual(res2['trades_executed'], 0)

            summary = svc.get_summary(
                include_preview=True,
                db=pdb,
                preloaded_data=data,
                preloaded_bench=bench,
                preloaded_names=names,
            )
            self.assertEqual(summary['account']['board'], 'main')
            self.assertEqual(summary['account']['initial_cash'], 50000.0)
            self.assertIsNotNone(summary['next_day_preview'])
            eq = svc.get_equity_curve(db=pdb)
            self.assertEqual(len(eq), 15)

    def test_limit_down_defers_sell_and_executes_next_day_with_t1(self):
        dates = pd.bdate_range('2026-06-01', periods=80)
        bench = _make_series(dates, 3800.0, 0.001, volume=1e9)
        s = _make_series(dates, 20.0, 0.001, volume=2_000_000.0)
        # 倒数第 3 天（T-2）暴跌 12% 触发硬止损；
        # 倒数第 2 天（T-1）一字跌停（O=H=L=C=prev*0.90），应被拦截顺延；
        # 最后 1 天（T）正常低开可卖，应成交并清仓！
        p_t3 = float(s.iloc[-4]['close'])
        p_t2 = round(p_t3 * 0.88, 2)
        s.iloc[-3] = [p_t3 * 0.98, p_t3 * 0.98, p_t2, p_t2, 2_000_000.0]
        p_ld = round(p_t2 * 0.90, 2)
        s.iloc[-2] = [p_ld, p_ld, p_ld, p_ld, 100_000.0]
        p_t0 = round(p_ld * 0.99, 2)
        s.iloc[-1] = [p_t0, p_t0 * 1.02, p_t0 * 0.98, p_t0 * 1.01, 2_000_000.0]

        with tempfile.TemporaryDirectory() as tmp:
            pdb = CNPaperDatabase(os.path.join(tmp, 'ld.db'))
            pdb.reset_account(
                board='main',
                strategy='cn_rs_momentum',
                initial_cash=50000.0,
                max_positions=4,
                position_pct=0.25,
                regime_enabled=False,
                start_date=str(dates[-4].date()),
            )
            # 预先建仓在 T-5，确保不触发 T+1，last_run_date 设为 T-3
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

            # 先推进到倒数第 2 天（一字跌停日）
            res_ld = svc.step_to_latest(
                db=pdb,
                preloaded_data={'600010': s.iloc[:-1]},
                preloaded_bench=bench.iloc[:-1],
                preloaded_names={'600010': '跌停顺延样例'},
            )
            self.assertEqual(res_ld['limit_down_deferred'], 1)
            pos_after_ld = pdb.get_positions()
            self.assertEqual(len(pos_after_ld), 1)
            self.assertEqual(pos_after_ld[0]['pending_exit_reason'], '硬止损')

            # 再推进到最后 1 天（开板），顺延卖单自动成交
            res_ok = svc.step_to_latest(
                db=pdb,
                preloaded_data={'600010': s},
                preloaded_bench=bench,
                preloaded_names={'600010': '跌停顺延样例'},
            )
            self.assertEqual(res_ok['trades_executed'], 1)
            self.assertEqual(pdb.get_positions(), [])
            sells = [t for t in pdb.get_trades() if t['action'] == 'SELL']
            self.assertEqual(len(sells), 1)
            self.assertEqual(sells[0]['trade_date'], str(dates[-1].date()))
            self.assertEqual(sells[0]['reason'], '硬止损')

    def test_cn_rotation_strategy_and_bear_regime_blocks_buys(self):
        dates = pd.bdate_range('2026-06-01', periods=95)
        # 构造熊市基准（末段连续大跌 > 12%）
        bench = _make_series(dates, 4200.0, 0.0005, volume=1e9)
        for idx in range(-22, 0):
            prev_c = float(bench.iloc[idx - 1]['close'])
            c = prev_c * 0.992
            bench.iloc[idx] = [prev_c, prev_c, c, c, 1e9]

        s1 = _make_series(dates, 15.0, 0.004, volume=2_000_000.0)
        with tempfile.TemporaryDirectory() as tmp:
            pdb = CNPaperDatabase(os.path.join(tmp, 'rot.db'))
            svc.reset_portfolio(
                board='main',
                strategy='cn_rotation',
                initial_cash=50000.0,
                max_positions=4,
                position_pct=0.25,
                rebalance_days=5,
                regime_enabled=True,
                start_date=str(dates[-6].date()),
                auto_backfill=True,
                db=pdb,
                preloaded_data={'600001': s1},
                preloaded_bench=bench,
                preloaded_names={'600001': '轮动样例'},
            )
            # 熊市避险期间开启风控应暂停新开仓
            self.assertEqual(pdb.get_positions(), [])
            summary = svc.get_summary(
                db=pdb,
                preloaded_data={'600001': s1},
                preloaded_bench=bench,
                preloaded_names={'600001': '轮动样例'},
            )
            self.assertEqual(summary['regime']['state'], 'bear')
            self.assertFalse(summary['next_day_preview']['allow_new'])

    def test_cn_paper_api_routes_and_zero_ib_insync(self):
        app = FastAPI()
        app.include_router(cn_router)
        client = TestClient(app)

        fake_summary = {'account': {'board': 'main', 'initial_cash': 50000.0}, 'positions': []}
        with patch.object(svc, 'get_summary', return_value=fake_summary), \
             patch.object(svc, 'get_equity_curve', return_value=[]), \
             patch.object(svc, 'get_trades', return_value=[]), \
             patch.object(svc, 'step_to_latest', return_value={'days_processed': 0, 'trades_executed': 0}):
            r1 = client.get('/api/cn/paper/summary')
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json()['account']['initial_cash'], 50000.0)

            r2 = client.get('/api/cn/paper/equity')
            self.assertEqual(r2.status_code, 200)

            r3 = client.get('/api/cn/paper/trades')
            self.assertEqual(r3.status_code, 200)

            r4 = client.post('/api/cn/paper/step')
            self.assertEqual(r4.status_code, 200)

        proc = subprocess.run(
            [
                sys.executable, '-c',
                'import sys, core.cn_paper_db, web.services.cn_paper_portfolio_svc, web.api.cn; '
                'assert "ib_insync" not in sys.modules',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == '__main__':
    unittest.main()
