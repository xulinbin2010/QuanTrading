"""策略实验室账本、无损迁移、多组合并行推进与 API 单元测试（全离线）。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from core.cn_paper_db import CNPaperDatabase
from core.lab_db import LabDatabase
from core.paper_db import PaperDatabase
from web.api.lab import router as lab_router
from web.services import lab_svc


def _make_df(closes: list[float], volumes: list[float], idx: pd.DatetimeIndex) -> pd.DataFrame:
    arr = np.array(closes, dtype=float)
    return pd.DataFrame(
        {
            'open': arr,
            'high': arr * 1.01,
            'low': arr * 0.99,
            'close': arr,
            'volume': np.array(volumes, dtype=float),
        },
        index=idx,
    )


class LabServiceTests(unittest.TestCase):
    def test_legacy_migration_preserves_old_tables_and_data(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'quant.db')
            us_db = PaperDatabase(db_path)
            us_db.ensure_account(universe='sp500+ndx', initial_cash=60000.0, start_date='2026-10-01')
            us_db.upsert_position(
                symbol='NVDA', shares=50, avg_cost=120.0, entry_date='2026-10-02',
                peak_price=130.0, atr_at_entry=4.5, sector='Technology',
            )
            us_db.add_trade(
                trade_date='2026-10-02', symbol='NVDA', action='BUY',
                shares=50, price=120.0, commission=0.35, reason='RS=+20%',
            )
            us_db.upsert_snapshot(
                snapshot_date='2026-10-02', net_liquidation=60500.0, cash=54000.0,
                market_value=6500.0, unrealized_pnl=500.0, realized_pnl=0.0,
                spy_close=550.0, positions_count=1,
            )
            us_db.update_account_state(cash=54000.0, last_run_date='2026-10-02')

            cn_db = CNPaperDatabase(db_path)
            cn_db.reset_account(
                board='main', strategy='cn_rs_momentum', initial_cash=50000.0,
                max_positions=4, position_pct=0.25, rebalance_days=10, rotation_top_n=4,
                regime_enabled=True, force_flat_in_bear=False, start_date='2026-10-10',
            )
            cn_db.upsert_snapshot(
                snapshot_date='2026-10-10', net_liquidation=50000.0, cash=50000.0,
                market_value=0.0, unrealized_pnl=0.0, realized_pnl=0.0,
                bench_close=4000.0, regime_state='bear', positions_count=0,
            )
            cn_db.update_account_state(cash=50000.0, last_run_date='2026-10-10', eval_day_counter=1)

            ldb = LabDatabase(db_path)
            ports = ldb.list_portfolios()
            self.assertEqual(len(ports), 2)
            self.assertEqual(ports[0]['id'], 1)
            self.assertEqual(ports[0]['market'], 'us')
            self.assertTrue(ports[0]['is_primary'])
            self.assertEqual(ports[1]['id'], 2)
            self.assertEqual(ports[1]['market'], 'cn')
            self.assertTrue(ports[1]['is_primary'])

            # 迁移后旧表数据完整保留
            self.assertIsNotNone(us_db.get_account())
            self.assertEqual(len(us_db.get_positions()), 1)
            self.assertIsNotNone(cn_db.get_account())
            self.assertEqual(len(cn_db.get_snapshots()), 1)

            # 幂等性：再次连接不重复插入
            ldb2 = LabDatabase(db_path)
            self.assertEqual(len(ldb2.list_portfolios()), 2)

            # 风控读取 US 主组合持仓
            syms, weights = lab_svc.get_primary_holdings_for_risk('us', db_path=db_path)
            self.assertEqual(syms, ['NVDA'])
            self.assertAlmostEqual(weights['NVDA'], 1.0)

    def test_warmup_forward_split_param_freeze_and_lifecycle(self):
        idx = pd.bdate_range('2025-01-02', periods=260)
        spy_c = np.linspace(400.0, 440.0, 260)
        aaa_c = np.linspace(80.0, 115.0, 260)
        aaa_v = np.full(260, 1_000_000.0)
        aaa_c[230:250] = np.linspace(116.0, 140.0, 20)
        aaa_v[230:235] = 3_500_000.0

        data_p1 = {
            'SPY': _make_df(spy_c[:245].tolist(), [5_000_000.0] * 245, idx[:245]),
            'AAA': _make_df(aaa_c[:245].tolist(), aaa_v[:245].tolist(), idx[:245]),
        }
        data_p2 = {
            'SPY': _make_df(spy_c[:255].tolist(), [5_000_000.0] * 255, idx[:255]),
            'AAA': _make_df(aaa_c[:255].tolist(), aaa_v[:255].tolist(), idx[:255]),
        }
        info_map = {'AAA': {'market_cap_b': 50.0, 'sector': 'Technology', 'industry': 'Semiconductors'}}

        class _Store1:
            def get(self, *args, **kwargs):
                return data_p1

        class _Store2:
            def get(self, *args, **kwargs):
                return data_p2

        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'lab.db')
            ldb = LabDatabase(db_path)

            # 1) 创建热启动组合 + 纯前向组合（启用恐慌子弹）
            with (
                patch.object(lab_svc, 'DataStore', return_value=_Store1()),
                patch('core.engine.runner.DataStore', return_value=_Store1()),
                patch('core.engine.runner.get_tickers', return_value=['AAA']),
                patch('core.engine.runner.get_stock_info', return_value=info_map),
            ):
                p_warm = lab_svc.create_portfolio(
                    name='美股热启动实验',
                    market='us',
                    strategy_id='rs_momentum',
                    universe='sp500+ndx',
                    initial_cash=60000.0,
                    start_date=str(idx[228].date()),
                    plugins={'panic_bullet': {'enabled': False}},
                    is_primary=True,
                    db=ldb,
                )
                pid_warm = int(p_warm['portfolio']['id'])
                self.assertEqual(p_warm['warmup']['advanced_days'], 17)

                snaps_warm = ldb.get_snapshots(pid_warm)
                self.assertEqual(len(snaps_warm), 17)
                self.assertTrue(all(s['is_warmup'] == 1 for s in snaps_warm))

                # 纯前向组合（start_date=None）应为空账本且启用 10% 子弹拆出
                p_fwd = lab_svc.create_portfolio(
                    name='美股纯前向+恐慌子弹',
                    market='us',
                    strategy_id='rs_momentum',
                    universe='sp500+ndx',
                    initial_cash=100000.0,
                    start_date=None,
                    plugins={'panic_bullet': {'enabled': True, 'reserve_pct': 0.10}},
                    db=ldb,
                )
                pid_fwd = int(p_fwd['portfolio']['id'])
                self.assertIsNone(p_fwd['warmup'])
                self.assertAlmostEqual(p_fwd['portfolio']['cash'], 90000.0)
                self.assertAlmostEqual(p_fwd['portfolio']['bullet_cash'], 10000.0)

            # 2) 验证参数冻结：篡改全局 config 后再推进，旧组合参数不应被污染
            orig_stop = config.STOP_LOSS_PCT
            try:
                config.STOP_LOSS_PCT = -0.01
                loaded_warm = ldb.get_portfolio(pid_warm)
                self.assertNotEqual(loaded_warm['params']['stop_loss_pct'], -0.01)

                # 暂停 p_fwd，再批量推进，p_fwd 不应推进，p_warm 应推进 10 个前向日
                lab_svc.update_status(pid_fwd, 'paused', db=ldb)
                with (
                    patch.object(lab_svc, 'DataStore', return_value=_Store2()),
                    patch('core.engine.runner.DataStore', return_value=_Store2()),
                    patch('core.engine.runner.get_tickers', return_value=['AAA']),
                    patch('core.engine.runner.get_stock_info', return_value=info_map),
                ):
                    step_res = lab_svc.step_all_running(market='us', auto_update=False, db=ldb)
                    self.assertEqual(step_res['processed'], 1)
                    self.assertEqual(step_res['results'][0]['advanced_days'], 10)
            finally:
                config.STOP_LOSS_PCT = orig_stop

            # 验证热启动/前向收益分拆
            detail = lab_svc.get_portfolio_detail(pid_warm, include_preview=False, db=ldb)
            self.assertTrue(detail['metrics']['has_warmup'])
            self.assertIsNotNone(detail['metrics']['warmup_return'])
            self.assertIsNotNone(detail['metrics']['forward_return'])

            # 3) 生命周期与权限约束：未归档不可删除、主组合不可删除、归档不可恢复
            with self.assertRaises(ValueError):
                lab_svc.delete_portfolio(pid_fwd, db=ldb)
            lab_svc.update_status(pid_fwd, 'archived', db=ldb)
            with self.assertRaises(ValueError):
                lab_svc.update_status(pid_fwd, 'running', db=ldb)
            lab_svc.delete_portfolio(pid_fwd, db=ldb)
            self.assertIsNone(ldb.get_portfolio(pid_fwd))

            # 克隆与切换主组合
            cloned = lab_svc.clone_portfolio(pid_warm, name='克隆测试', db=ldb)
            pid_clone = int(cloned['portfolio']['id'])
            lab_svc.set_primary(pid_clone, db=ldb)
            self.assertEqual(int(ldb.get_primary_portfolio('us')['id']), pid_clone)
            # 原主组合归档后即可删除
            lab_svc.update_status(pid_warm, 'archived', db=ldb)
            lab_svc.delete_portfolio(pid_warm, db=ldb)

    def test_lab_fastapi_endpoints(self):
        app = FastAPI()
        app.include_router(lab_router)
        client = TestClient(app)
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'api_lab.db')
            with patch.object(config, 'DB_PATH', db_path):
                meta_resp = client.get('/api/lab/strategies')
                self.assertEqual(meta_resp.status_code, 200)
                self.assertIn('strategies', meta_resp.json())

                list_resp = client.get('/api/lab/portfolios')
                self.assertEqual(list_resp.status_code, 200)
                self.assertEqual(list_resp.json()['items'], [])

                for bad_u in ('sp500', 'nasdaq100'):
                    bad_resp = client.post('/api/lab/portfolios', json={
                        'name': '非法单池',
                        'market': 'us',
                        'strategy_id': 'rs_momentum',
                        'universe': bad_u,
                        'initial_cash': 60000.0,
                    })
                    self.assertEqual(bad_resp.status_code, 400)

    def test_portfolio_playbook_sizing_stop_alert_and_earnings_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'playbook.db')
            ldb = LabDatabase(db_path)

            idx = pd.bdate_range('2025-01-02', periods=240)
            spy_close = [400.0 + i * 0.25 for i in range(len(idx))]
            # AAA: 强突破放量买点候选
            aaa_close = [100.0 + i * 0.35 for i in range(len(idx))]
            aaa_vol = [1_000_000.0] * (len(idx) - 1) + [2_400_000.0]
            # BBB: 已有持仓，现价逼近硬止损线（距止损 <= 3%）
            bbb_close = [100.0] * (len(idx) - 1) + [94.0]
            vix_close = [16.0] * len(idx)

            base_vol = [1_000_000.0] * len(idx)
            preloaded = {
                'SPY': _make_df(spy_close, base_vol, idx),
                'AAA': _make_df(aaa_close, aaa_vol, idx),
                'BBB': _make_df(bbb_close, base_vol, idx),
                '^VIX': _make_df(vix_close, base_vol, idx),
            }
            info_map = {
                'AAA': {'sector': 'Technology', 'industry': 'Semiconductors', 'market_cap_b': 220.0, 'roe': 0.28, 'revenue_growth': 0.35, 'debt_to_equity': 0.4},
                'BBB': {'sector': 'Technology', 'industry': 'Software', 'market_cap_b': 150.0, 'roe': 0.18, 'revenue_growth': 0.12, 'debt_to_equity': 0.6},
            }

            class _Store:
                def get(self, syms, **_kw):
                    return {s: preloaded[s] for s in syms if s in preloaded}

            with (
                patch.object(lab_svc, 'DataStore', return_value=_Store()),
                patch('core.engine.runner.DataStore', return_value=_Store()),
                patch('core.engine.runner.get_tickers', return_value=['AAA', 'BBB']),
                patch('core.engine.runner.get_stock_info', return_value=info_map),
            ):
                created = lab_svc.create_portfolio(
                    name='美股决策测试',
                    market='us',
                    strategy_id='rs_momentum',
                    universe='sp500+ndx',
                    initial_cash=100000.0,
                    start_date=None,
                    params_override={
                        'stop_loss_pct': -0.08,
                        'atr_stop_multiplier': 2.5,
                        'atr_stop_floor': -0.08,
                        'max_entry_slippage': 0.02,
                        'position_pct': 0.15,
                        'max_positions': 6,
                        'max_per_sector': 3,
                    },
                    db=ldb,
                )
                pid = int(created['portfolio']['id'])
                recent_entry = str(idx[-4].date())
                # 种入一条 BBB 持仓（新近建仓，均价 100，当前 94，止损 92，距止损 2.1% → danger）
                conn = ldb.connect()
                conn.execute(
                    """
                    INSERT INTO lab_positions (
                        portfolio_id, symbol, sleeve, name, shares, avg_cost,
                        buy_commission, entry_date, peak_price, last_close, atr_at_entry, sector
                    ) VALUES (?, 'BBB', 'main', 'BBB', 100, 100.0, 0.35, ?, 100.0, 94.0, NULL, 'Technology')
                    """,
                    (pid, recent_entry),
                )
                conn.execute("UPDATE lab_portfolios SET cash = 90000.0 WHERE id = ?", (pid,))

                pb = lab_svc.get_portfolio_playbook(
                    pid,
                    db=ldb,
                    preloaded_data=preloaded,
                    preloaded_info=info_map,
                )

            self.assertEqual(pb['portfolio']['id'], pid)
            self.assertEqual(pb['summary']['holdings_count'], 1)
            self.assertEqual(pb['summary']['danger_holdings_count'], 1)
            self.assertEqual(pb['holdings_risk'][0]['symbol'], 'BBB')
            self.assertEqual(pb['holdings_risk'][0]['alert_level'], 'danger')
            self.assertLessEqual(pb['holdings_risk'][0]['stop_distance_pct'], 0.03)

            # AAA 应出现在候选买入，并算出精确股数、最高可追价(+2%)、初始止损价与单笔最大风险
            aaa_buys = [b for b in pb['buys'] if b['symbol'] == 'AAA']
            self.assertEqual(len(aaa_buys), 1)
            b = aaa_buys[0]
            self.assertGreater(b['suggested_shares'], 0)
            self.assertAlmostEqual(b['max_chase_price'], round(b['ref_price'] * 1.02, 2), places=2)
            self.assertIsNotNone(b['initial_stop_price'])
            self.assertGreater(b['max_risk_amount'], 0)
            self.assertEqual(b['sector_held_count'], 1)

            # 验证 FastAPI 路由 /playbook 与 /earnings-alerts
            app = FastAPI()
            app.include_router(lab_router)
            client = TestClient(app)
            with patch('web.api.lab.lab_svc.get_portfolio_playbook', return_value=pb):
                r_pb = client.get(f'/api/lab/portfolios/{pid}/playbook')
                self.assertEqual(r_pb.status_code, 200)
                self.assertEqual(r_pb.json()['summary']['danger_holdings_count'], 1)

            with (
                patch('core.earnings.prefetch_earnings_detail', return_value={}),
                patch('core.earnings.check_earnings_block', return_value=(True, '距财报仅 1 个交易日 (12-15 AMC)')),
                patch('core.earnings.format_holding_earnings_badge', return_value='⚠️ 财报: 距今 1 交易日'),
            ):
                r_ea = client.get('/api/lab/earnings-alerts?symbols=AAA,BBB')
                self.assertEqual(r_ea.status_code, 200)
                data_ea = r_ea.json()
                self.assertTrue(data_ea['AAA']['blocked'])
                self.assertIn('距财报', data_ea['AAA']['block_reason'])
                self.assertIn('财报', data_ea['BBB']['holding_badge'])


if __name__ == '__main__':
    unittest.main()
