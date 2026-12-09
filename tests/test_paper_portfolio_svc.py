"""本地模拟盘（Paper Portfolio）服务单元测试（使用临时 SQLite 与构造行情，不联网）。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from web.services import paper_portfolio_svc as svc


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
        # AAA：前230天平稳上涨满足 MA50>MA200，第235天放量突破，之后延续几天，第245天后大跌触发止损
        aaa_closes = np.linspace(80.0, 100.0, 260)
        aaa_vols = np.full(260, 1_000_000.0)
        aaa_closes[235:245] = np.linspace(112.0, 120.0, 10)
        aaa_vols[235] = 3_500_000.0
        aaa_closes[245:] = 70.0  # 跌破止损线

        bbb_closes = np.linspace(100.0, 95.0, 260)  # 跑输 SPY，不触发买入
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
            start_str = str(idx[230].date())
            with (
                patch.object(svc, 'get_tickers', return_value=['AAA', 'BBB']),
                patch.object(svc, 'get_stock_info', return_value=info_map),
                patch.object(svc, 'DataStore', return_value=_Store1()),
            ):
                res = svc.reset_portfolio(
                    strategy='rs_momentum',
                    initial_cash=60000.0,
                    start_date=start_str,
                    pool_mode='strict',
                    universe='sp500',
                    auto_backfill=True,
                    auto_update=False,
                    db_path=db_path,
                )
                self.assertEqual(res['step']['advanced_days'], 12)
                self.assertGreaterEqual(res['step']['trades_executed'], 1)

                summary1 = svc.get_summary(include_preview=False, db_path=db_path)
                self.assertEqual(summary1['metrics']['positions_count'], 1)
                self.assertEqual(summary1['positions'][0]['symbol'], 'AAA')

                # 同一天重复步进应完全幂等
                again = svc.step_to_latest(auto_update=False, db_path=db_path)
                self.assertEqual(again['advanced_days'], 0)
                self.assertEqual(again['trades_executed'], 0)

                # 验证风控持仓权重导出
                syms, weights = svc.get_paper_holdings_for_risk(db_path=db_path)
                self.assertEqual(syms, ['AAA'])
                self.assertAlmostEqual(sum(weights.values()), 1.0, places=4)

            # 推进到第 250 天，AAA 大跌应触发止损平仓
            with (
                patch.object(svc, 'get_tickers', return_value=['AAA', 'BBB']),
                patch.object(svc, 'get_stock_info', return_value=info_map),
                patch.object(svc, 'DataStore', return_value=_Store2()),
            ):
                step2 = svc.step_to_latest(auto_update=False, db_path=db_path)
                self.assertEqual(step2['advanced_days'], 8)
                summary2 = svc.get_summary(include_preview=False, db_path=db_path)
                self.assertEqual(summary2['metrics']['positions_count'], 0)
                trades = svc.get_trades(db_path=db_path)
                sells = [t for t in trades if t['action'] == 'SELL']
                self.assertEqual(len(sells), 1)
                self.assertLess(sells[0]['pnl'], 0)

                eq = svc.get_equity_curve(db_path=db_path)
                self.assertEqual(len(eq), 20)

    def test_legacy_ai_account_auto_migrates_to_objective_rs_strict(self):
        from core.paper_db import PaperDatabase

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
                acc = db.ensure_account()
                self.assertEqual(acc['strategy'], 'rs_momentum')
                self.assertEqual(acc['pool_mode'], 'strict')
                self.assertEqual(acc['universe'], 'sp500+ndx')
            finally:
                db.close()

    def test_get_summary_uses_latest_close_within_30d_window(self):
        from core.data_store import DataStore
        from core.paper_db import PaperDatabase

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

            with patch.object(svc, 'DataStore', return_value=store):
                summary = svc.get_summary(include_preview=False, db_path=db_path)

            pos = summary['positions'][0]
            self.assertEqual(pos['cur_price'], 125.0)
            self.assertEqual(pos['unrealized_pnl'], 2500.0)
            self.assertAlmostEqual(pos['unrealized_pnl_pct'], 0.25, places=4)
            self.assertEqual(summary['metrics']['unrealized_pnl'], 2500.0)


if __name__ == '__main__':
    unittest.main()
