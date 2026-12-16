"""美股策略实验室（替代原单账户 Paper Portfolio）离线单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.data_store import DataStore
from core.lab_db import LabDatabase
from core.paper_db import PaperDatabase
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


class PaperPortfolioTests(unittest.TestCase):
    def test_rs_momentum_step_idempotent_and_stop_loss(self):
        idx = pd.bdate_range('2025-01-02', periods=260)
        spy_closes = np.linspace(400.0, 440.0, 260)
        aaa_closes = np.linspace(80.0, 100.0, 260)
        aaa_vols = np.full(260, 1_000_000.0)
        aaa_closes[235:245] = np.linspace(112.0, 120.0, 10)
        aaa_vols[235] = 3_500_000.0
        aaa_closes[245:] = 70.0

        bbb_closes = np.linspace(100.0, 95.0, 260)
        bbb_vols = np.full(260, 800_000.0)

        data_phase1 = {
            'SPY': _make_df(spy_closes[:242].tolist(), [5_000_000.0] * 242, idx[:242]),
            'AAA': _make_df(aaa_closes[:242].tolist(), aaa_vols[:242].tolist(), idx[:242]),
            'BBB': _make_df(bbb_closes[:242].tolist(), bbb_vols[:242].tolist(), idx[:242]),
        }
        data_phase2 = {
            'SPY': _make_df(spy_closes[:250].tolist(), [5_000_000.0] * 250, idx[:250]),
            'AAA': _make_df(aaa_closes[:250].tolist(), aaa_vols[:250].tolist(), idx[:250]),
            'BBB': _make_df(bbb_closes[:250].tolist(), bbb_vols[:250].tolist(), idx[:250]),
        }

        class _Store1:
            def get(self, *args, **kwargs):
                return data_phase1

        class _Store2:
            def get(self, *args, **kwargs):
                return data_phase2

        info_map = {
            'AAA': {'market_cap_b': 50.0, 'sector': 'Technology', 'industry': 'Semiconductors'},
            'BBB': {'market_cap_b': 50.0, 'sector': 'Financials', 'industry': 'Banks'},
        }

        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'paper.db')
            ldb = LabDatabase(db_path)
            start_str = str(idx[230].date())
            with (
                patch('core.engine.runner.get_tickers', return_value=['AAA', 'BBB']),
                patch('core.engine.runner.get_stock_info', return_value=info_map),
                patch('core.engine.runner.DataStore', return_value=_Store1()),
                patch.object(lab_svc, 'DataStore', return_value=_Store1()),
            ):
                res = lab_svc.create_portfolio(
                    name='美股测试',
                    market='us',
                    strategy_id='rs_momentum',
                    universe='sp500+ndx',
                    initial_cash=60000.0,
                    start_date=start_str,
                    is_primary=True,
                    db=ldb,
                )
                pid = int(res['portfolio']['id'])
                self.assertEqual(res['warmup']['advanced_days'], 12)
                self.assertGreaterEqual(res['warmup']['trades_executed'], 1)

                detail1 = lab_svc.get_portfolio_detail(pid, include_preview=False, db=ldb)
                self.assertEqual(detail1['metrics']['positions_count'], 1)
                self.assertEqual(detail1['positions'][0]['symbol'], 'AAA')

                again = lab_svc.step_portfolio(pid, auto_update=False, db=ldb)
                self.assertEqual(again['advanced_days'], 0)
                self.assertEqual(again['trades_executed'], 0)

                syms, weights = lab_svc.get_primary_holdings_for_risk('us', db_path=db_path)
                self.assertEqual(syms, ['AAA'])
                self.assertAlmostEqual(sum(weights.values()), 1.0, places=4)

            with (
                patch('core.engine.runner.get_tickers', return_value=['AAA', 'BBB']),
                patch('core.engine.runner.get_stock_info', return_value=info_map),
                patch('core.engine.runner.DataStore', return_value=_Store2()),
                patch.object(lab_svc, 'DataStore', return_value=_Store2()),
            ):
                step2 = lab_svc.step_portfolio(pid, auto_update=False, db=ldb)
                self.assertEqual(step2['advanced_days'], 8)
                detail2 = lab_svc.get_portfolio_detail(pid, include_preview=False, db=ldb)
                self.assertEqual(detail2['metrics']['positions_count'], 0)
                trades = lab_svc.get_trades(pid, db=ldb)
                sells = [t for t in trades if t['action'] == 'SELL']
                self.assertEqual(len(sells), 1)
                self.assertLess(sells[0]['pnl'], 0)
                eq = lab_svc.get_equity_curve(pid, db=ldb)
                self.assertEqual(len(eq), 20)

    def test_legacy_ai_account_auto_migrates_to_objective_rs_strict(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'paper_legacy.db')
            db = PaperDatabase(db_path=db_path)
            try:
                conn = db.connect()
                conn.execute(
                    """
                    INSERT INTO paper_account (
                        id, strategy, pool_mode, universe, top_n, rebalance_days,
                        initial_cash, cash, start_date, last_run_date, created_at, updated_at
                    ) VALUES (1, 'ai_momentum', 'ai', 'ai', 4, 5, 60000.0, 60000.0, '2026-01-01', NULL, '2026-01-01', '2026-01-01')
                    """
                )
                conn.commit()
            finally:
                db.close()
            ldb = LabDatabase(db_path=db_path)
            ports = ldb.list_portfolios()
            self.assertEqual(len(ports), 1)
            self.assertEqual(ports[0]['strategy_id'], 'rs_momentum')
            self.assertEqual(ports[0]['universe'], 'sp500+ndx')

    def test_get_detail_uses_latest_close_within_window(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / 'paper_real_ds.db')
            store = DataStore(td)
            end_d = pd.Timestamp(store._last_trading_day())
            idx = pd.bdate_range(end=end_d, periods=25)
            _make_df([500.0] * len(idx), [5_000_000.0] * len(idx), idx).to_parquet(
                store.stocks_dir / 'SPY.parquet'
            )
            closes = np.linspace(100.0, 125.0, len(idx)).tolist()
            _make_df(closes, [1_000_000.0] * len(idx), idx).to_parquet(
                store.stocks_dir / 'ANET.parquet'
            )

            db = PaperDatabase(db_path=db_path)
            try:
                db.reset_account(
                    strategy='rs_momentum',
                    initial_cash=60000.0,
                    start_date=str(idx[0].date()),
                    pool_mode='strict',
                    universe='sp500+ndx',
                )
                db.upsert_position(
                    symbol='ANET',
                    shares=100,
                    avg_cost=100.0,
                    entry_date=str(idx[0].date()),
                    peak_price=125.0,
                )
            finally:
                db.close()

            ldb = LabDatabase(db_path=db_path)
            with (
                patch('core.engine.runner.DataStore', return_value=store),
                patch.object(lab_svc, 'DataStore', return_value=store),
                patch('core.engine.runner.get_tickers', return_value=['ANET']),
                patch('core.engine.runner.get_stock_info', return_value={'ANET': {'sector': 'Technology'}}),
            ):
                detail = lab_svc.get_portfolio_detail(1, include_preview=False, db=ldb)

            pos = detail['positions'][0]
            self.assertEqual(pos['current_price'], 125.0)
            self.assertEqual(pos['unrealized_pnl'], 2500.0)
            self.assertAlmostEqual(pos['return'], 0.25, places=4)


if __name__ == '__main__':
    unittest.main()
