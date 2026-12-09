"""禁止将 VIX 等参考指数作为普通股票选股/回测/模拟/下单交易的回归测试（全离线）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auto_trader
from core import universe
from core.trading import Trading
from strategies.ema_pullback import run_ema_pullback_backtest
from tests import backtest_rs
from web.api.single_backtest import router as single_bt_router
from web.services import paper_portfolio_svc


def _make_ohlcv(closes: list[float], volumes: list[float], idx: pd.DatetimeIndex) -> pd.DataFrame:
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


class NoVixTradingTests(unittest.TestCase):
    def test_is_non_tradable_symbol(self):
        for bad in ('^VIX', 'VIX', 'vix', '^VIX3M', 'VIX3M', '^GSPC', '^TNX', '', '   ', None):
            self.assertTrue(universe.is_non_tradable_symbol(bad), f'Expected blocked: {bad!r}')

        for good in ('V', 'NVDA', 'SPY', 'BRK-B', 'VRTX', 'MSFT'):
            self.assertFalse(universe.is_non_tradable_symbol(good), f'Expected allowed: {good!r}')

    def test_universe_filters_vix_from_extra_and_tickers(self):
        filtered = universe._append_extra(['NVDA', '^VIX', 'VIX'], extra=['vix', '^VIX3M', 'AMD'])
        self.assertEqual(filtered, ['NVDA', 'AMD'])

        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as f:
            f.write("NVDA\n^VIX\nVIX\n^VIX3M\nAMD # comment\n")
            tmp_path = f.name
        try:
            with (
                patch.object(universe, '_EXTRA_TICKERS_FILE', tmp_path),
                patch.object(
                    universe,
                    'get_sp500_tickers',
                    side_effect=lambda extra=None, local_only=False: universe._append_extra(['AAPL', '^VIX'], extra),
                ),
            ):
                loaded_extra = universe.load_extra_tickers()
                self.assertEqual(loaded_extra, ['NVDA', 'AMD'])
                all_t = universe.get_tickers('sp500', extra=['VIX', '^VIX', 'MSFT'])
                self.assertEqual(all_t, ['AAPL', 'MSFT', 'NVDA', 'AMD'])
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    def test_backtest_rs_excludes_vix_from_trades_but_keeps_vix_brake(self):
        idx = pd.bdate_range('2024-01-02', periods=260)
        spy_closes = np.linspace(400.0, 440.0, 260)

        # 构造 ^VIX：前段平稳在 15，第 215-245 天温和突破至 25（<30，避免自身触发熔断），
        # 具备强 RS + 突破 + 放量；第 245 天后飙升 >= 30 触发 VIX 熔断参考参数。
        vix_closes = np.full(260, 15.0)
        vix_closes[215:245] = np.linspace(16.0, 28.0, 30)
        vix_closes[245:] = 36.0
        vix_vols = np.full(260, 1_000_000.0)
        vix_vols[215:245] = 4_000_000.0

        nvda_closes = np.linspace(100.0, 130.0, 260)
        nvda_vols = np.full(260, 1_000_000.0)
        nvda_closes[220:] = np.linspace(135.0, 165.0, 40)
        nvda_vols[220] = 3_500_000.0

        preloaded = {
            'SPY': _make_ohlcv(spy_closes.tolist(), [5_000_000.0] * 260, idx),
            '^VIX': _make_ohlcv(vix_closes.tolist(), vix_vols.tolist(), idx),
            'NVDA': _make_ohlcv(nvda_closes.tolist(), nvda_vols.tolist(), idx),
        }
        preloaded_info = {
            'NVDA': {'sector': 'Information Technology', 'industry': 'Semiconductors', 'market_cap_b': 2000.0},
            '^VIX': {},
        }

        with patch.object(backtest_rs, 'get_tickers', return_value=['NVDA']):
            result = backtest_rs.run_backtest(
                start=str(idx[200].date()),
                end=str(idx[-1].date()),
                universe='sp500',
                pool_mode='strict',
                daily=True,
                min_cap_b=None,
                max_cap_b=None,
                deny_industries=[],
                preloaded_data=preloaded,
                preloaded_info=preloaded_info,
            )

        trade_syms = {t['symbol'] for t in result['trades']}
        open_syms = {p['symbol'] for p in result['open_positions']}
        daily_syms = {
            h['symbol']
            for snap in result['daily_holdings']
            for h in snap.get('holdings', [])
        }
        self.assertNotIn('^VIX', trade_syms)
        self.assertNotIn('^VIX', open_syms)
        self.assertNotIn('^VIX', daily_syms)
        self.assertGreater(result['summary']['vix_brake_days'], 0)

    def test_auto_trader_scan_signals_excludes_vix_but_computes_regime(self):
        idx = pd.bdate_range('2024-01-02', periods=260)
        spy_closes = np.linspace(400.0, 430.0, 260)
        vix_closes = np.linspace(15.0, 29.0, 260)  # < 30 避免自身熔断，同时满足上升突破
        vix_closes[-1] = 35.0                      # 最后一天触发 VIX 熔断
        vix_vols = np.full(260, 1_000_000.0)
        vix_vols[-5:] = 4_000_000.0

        nvda_closes = np.linspace(100.0, 140.0, 260)
        nvda_vols = np.full(260, 1_000_000.0)
        nvda_vols[-1] = 3_500_000.0

        fake_data = {
            'SPY': _make_ohlcv(spy_closes.tolist(), [5_000_000.0] * 260, idx),
            '^VIX': _make_ohlcv(vix_closes.tolist(), vix_vols.tolist(), idx),
            'NVDA': _make_ohlcv(nvda_closes.tolist(), nvda_vols.tolist(), idx),
        }

        class _FakeStore:
            def get(self, *args, **kwargs):
                return fake_data

        with (
            patch.object(auto_trader, 'get_tickers', return_value=['NVDA']),
            patch.object(auto_trader, 'DataStore', return_value=_FakeStore()),
            patch.object(auto_trader, 'get_insider_buys', return_value={}),
            patch.object(auto_trader, 'get_stock_info', return_value={'NVDA': {'market_cap_b': 2000.0, 'sector': 'Technology', 'industry': 'Semiconductors'}}),
            patch.object(auto_trader, 'prefetch_earnings', return_value={}),
        ):
            sig = auto_trader.scan_signals(held_symbols=['^VIX'], universe='sp500')

        self.assertNotIn('^VIX', [b['symbol'] for b in sig['buy']])
        self.assertNotIn('^VIX', sig['_prices'])
        self.assertNotIn('^VIX', sig['_rs_scores'])
        self.assertNotIn('^VIX', sig['_signal_map'])
        self.assertEqual(sig['_vix'], 35.0)
        self.assertTrue(sig['_vix_brake'])
        self.assertIsNotNone(sig['_mss'])

    def test_trading_blocks_vix_orders(self):
        mock_ib = MagicMock()
        trader = Trading(mock_ib, db=None)
        self.assertIsNone(trader.market_buy('^VIX', 10))
        self.assertIsNone(trader.limit_buy('VIX', 10, 20.0))
        self.assertIsNone(trader.market_sell('^VIX3M', 5))
        mock_ib.qualifyContracts.assert_not_called()
        mock_ib.placeOrder.assert_not_called()

    def test_single_backtest_rejects_vix(self):
        with self.assertRaises(ValueError):
            run_ema_pullback_backtest('^VIX', '2025-01-01', '2025-06-01')
        with self.assertRaises(ValueError):
            run_ema_pullback_backtest('VIX', '2025-01-01', '2025-06-01')

        app = FastAPI()
        app.include_router(single_bt_router)
        client = TestClient(app)
        for bad_sym in ('^VIX', 'VIX'):
            resp = client.post('/api/single-bt/run', json={
                'symbol': bad_sym,
                'start': '2025-01-01',
                'end': '2025-06-01',
            })
            self.assertEqual(resp.status_code, 400)

    def test_paper_portfolio_context_excludes_vix_from_stock_data(self):
        idx = pd.bdate_range('2024-01-02', periods=220)
        fake_data = {
            'SPY': _make_ohlcv(np.linspace(400.0, 430.0, 220).tolist(), [5_000_000.0] * 220, idx),
            '^VIX': _make_ohlcv(np.linspace(14.0, 22.0, 220).tolist(), [1_000_000.0] * 220, idx),
            'NVDA': _make_ohlcv(np.linspace(100.0, 150.0, 220).tolist(), [2_000_000.0] * 220, idx),
        }

        class _FakeStore:
            def get(self, *args, **kwargs):
                return fake_data

        with (
            patch.object(paper_portfolio_svc, 'get_tickers', return_value=['NVDA']),
            patch.object(paper_portfolio_svc, 'DataStore', return_value=_FakeStore()),
            patch.object(paper_portfolio_svc, 'get_stock_info', return_value={'NVDA': {'market_cap_b': 2000.0, 'sector': 'Technology', 'industry': 'Semiconductors'}}),
        ):
            ctx = paper_portfolio_svc._prepare_rs_context(
                universe='sp500',
                pool_mode='strict',
                start_date=str(idx[200].date()),
                held_symbols=[],
                auto_update=False,
            )

        self.assertNotIn('^VIX', ctx['stock_data'])
        self.assertNotIn('^VIX', ctx['signals'])
        self.assertFalse(ctx['vix_close_series'].empty)


if __name__ == '__main__':
    unittest.main()
