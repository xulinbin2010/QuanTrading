"""美股多数据源级联（IBKR → 东方财富 → 腾讯 → Yahoo）离线单元测试。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from core.data_store import DataStore, run_cli
from core.us_fallback_feed import USFallbackFeed


def _ohlcv(dates: list[str], closes: list[float], volumes: list[float] | None = None) -> pd.DataFrame:
    vols = volumes if volumes is not None else [1_000_000.0] * len(dates)
    return pd.DataFrame(
        {
            'open': closes,
            'high': [c + 1.0 for c in closes],
            'low': [c - 1.0 for c in closes],
            'close': closes,
            'volume': vols,
        },
        index=pd.to_datetime(dates),
    )


class USFallbackFeedTests(unittest.TestCase):
    def test_eastmoney_mapping_cache_and_direct_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / '.us_fallback_secids.json'
            feed = USFallbackFeed(cache_path=cache_file)
            self.assertFalse(feed._session().trust_env)
            # ^ 开头指数直接跳过
            self.assertEqual(feed.fetch('^VIX', '2026-12-01', '2026-12-09'), (None, None))

            calls: list[str] = []

            def fake_get(url, params=None, timeout=8.0):
                secid = (params or {}).get('secid', '')
                calls.append(secid)
                resp = MagicMock(status_code=200)
                if secid == '106.BF_B':
                    resp.json.return_value = {
                        'data': {
                            'klines': [
                                '2026-12-08,29.50,29.23,29.63,29.06,1811800',
                                '2026-12-09,29.27,28.95,29.27,28.68,2050000',
                            ]
                        }
                    }
                else:
                    resp.json.return_value = {'data': None}
                return resp

            with patch.object(feed._session(), 'get', side_effect=fake_get):
                df = feed.fetch_eastmoney('BF-B', '2026-12-08', '2026-12-09')
                self.assertIsNotNone(df)
                self.assertEqual(df['close'].tolist(), [29.23, 28.95])
                self.assertEqual(calls, ['105.BF_B', '106.BF_B'])
                feed.flush_cache()

            saved = json.loads(cache_file.read_text(encoding='utf-8'))
            self.assertEqual(saved['eastmoney']['BF-B'], '106.BF_B')

            # 重新加载缓存后，第二次只需 1 次请求直接命中 106.BF_B
            feed2 = USFallbackFeed(cache_path=cache_file)
            calls2: list[str] = []

            def fake_get2(url, params=None, timeout=8.0):
                calls2.append((params or {}).get('secid', ''))
                resp = MagicMock(status_code=200)
                resp.json.return_value = {
                    'data': {'klines': ['2026-12-09,29.27,28.95,29.27,28.68,2050000']}
                }
                return resp

            with patch.object(feed2._session(), 'get', side_effect=fake_get2):
                df2 = feed2.fetch_eastmoney('BF-B', '2026-12-09', '2026-12-09')
                self.assertIsNotNone(df2)
                self.assertEqual(calls2, ['106.BF_B'])

    def test_tencent_qfq_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = USFallbackFeed(cache_path=Path(tmp) / 'cache.json')

            def fake_get(url, params=None, timeout=8.0):
                param = (params or {}).get('param', '')
                resp = MagicMock(status_code=200)
                if param.startswith('usABT.N,'):
                    resp.json.return_value = {
                        'data': {
                            'usABT.N': {
                                'qfqday': [
                                    ['2026-12-08', '106.82', '107.67', '108.88', '106.22', '8189025.00'],
                                    ['2026-12-09', '108.19', '105.08', '108.19', '104.39', '6520097.00'],
                                ]
                            }
                        }
                    }
                else:
                    resp.json.return_value = {'data': {}}
                return resp

            with patch.object(feed._session(), 'get', side_effect=fake_get):
                df = feed.fetch_tencent('ABT', '2026-12-08', '2026-12-09')
            self.assertIsNotNone(df)
            self.assertEqual(df['close'].tolist(), [107.67, 105.08])
            self.assertEqual(df['volume'].tolist(), [8189025.0, 6520097.0])


class DataStoreMultiSourceCascadeTests(unittest.TestCase):
    def test_ibkr_volume_calibration_and_vix_zero_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DataStore(tmp, source_order=('ibkr',))
            # 本地历史 ABT 全市场成交量约为 8M
            old_abt = _ohlcv(
                ['2026-12-04', '2026-12-07', '2026-12-08'],
                [103.81, 106.47, 107.67],
                [8_000_000.0, 6_000_000.0, 8_000_000.0],
            )
            old_abt.to_parquet(store.stocks_dir / 'ABT.parquet')

            # IBKR 返回 RTH 成交量恰好是全市场的 50%（比例 2.0x）
            ib_abt = _ohlcv(
                ['2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09'],
                [103.81, 106.47, 107.67, 105.08],
                [4_000_000.0, 3_000_000.0, 4_000_000.0, 3_250_000.0],
            )
            self.assertTrue(store._save_update('ABT', ib_abt, refresh=False, source='ibkr'))
            merged = pd.read_parquet(store.stocks_dir / 'ABT.parquet')
            # 历史行原样保留，新增 12-09 成交量按 2.0x 校准为 6,500,000
            self.assertEqual(merged.loc['2026-12-08', 'volume'], 8_000_000.0)
            self.assertEqual(merged.loc['2026-12-09', 'volume'], 6_500_000.0)

            # ^VIX 成交量为 0，不做校准且正常落盘
            old_vix = _ohlcv(['2026-12-08'], [21.83], [0.0])
            old_vix.to_parquet(store.stocks_dir / '^VIX.parquet')
            ib_vix = _ohlcv(['2026-12-08', '2026-12-09'], [21.83, 20.73], [0.0, 0.0])
            self.assertTrue(store._save_update('^VIX', ib_vix, refresh=False, source='ibkr'))
            vix_merged = pd.read_parquet(store.stocks_dir / '^VIX.parquet')
            self.assertEqual(vix_merged.loc['2026-12-09', 'close'], 20.73)
            self.assertEqual(vix_merged.loc['2026-12-09', 'volume'], 0.0)

    def test_cascade_ibkr_to_eastmoney_to_tencent_and_strict_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 构造 4 只标的：
            #   AAA -> IBKR 成功
            #   BBB -> IBKR 返回 None，东方财富成功
            #   CCC -> IBKR/东财失败，腾讯成功
            #   BAD -> 东财价格与本地重叠不匹配（>0.5%），拒写保留旧档
            for sym, px in [('AAA', 100.0), ('BBB', 200.0), ('CCC', 300.0), ('BAD', 400.0)]:
                _ohlcv(['2026-12-08'], [px]).to_parquet(Path(tmp) / 'stocks' / f'{sym}.parquet' if False else Path(tmp) / f'{sym}.tmp')

            class FakeIB:
                pacing_tripped = False
                def is_connected(self): return True
                def fetch_range(self, sym, start, end):
                    if sym == 'AAA':
                        return _ohlcv(['2026-12-08', '2026-12-09'], [100.0, 102.0], [500_000.0, 600_000.0])
                    return None

            class FakeFeed:
                def fetch_eastmoney(self, sym, start, end):
                    if sym == 'BBB':
                        return _ohlcv(['2026-12-08', '2026-12-09'], [200.0, 205.0])
                    if sym == 'BAD':
                        # 重叠日价格 350 vs 本地 400（差 12.5%），应被拒写
                        return _ohlcv(['2026-12-08', '2026-12-09'], [350.0, 360.0])
                    return None
                def fetch_tencent(self, sym, start, end):
                    if sym == 'CCC':
                        return _ohlcv(['2026-12-08', '2026-12-09'], [300.0, 309.0])
                    return None
                def flush_cache(self): pass

            store = DataStore(
                tmp,
                ibkr_store=FakeIB(),
                fallback_feed=FakeFeed(),
                source_order=('ibkr', 'eastmoney', 'tencent'),
                ibkr_interval=0.0,
            )
            for sym, px in [('AAA', 100.0), ('BBB', 200.0), ('CCC', 300.0), ('BAD', 400.0)]:
                _ohlcv(['2026-12-08'], [px]).to_parquet(store.stocks_dir / f'{sym}.parquet')

            with patch.object(store, '_last_trading_day', return_value=date(2026, 12, 9)):
                changed = store.update(['AAA', 'BBB', 'CCC', 'BAD'], start='2026-12-01', end=None)

            self.assertTrue(changed)
            self.assertEqual(store._last_source_counts, {'ibkr': 1, 'eastmoney': 1, 'tencent': 1})
            self.assertEqual(pd.read_parquet(store.stocks_dir / 'AAA.parquet').loc['2026-12-09', 'volume'], 1_200_000.0)
            self.assertEqual(pd.read_parquet(store.stocks_dir / 'BBB.parquet').loc['2026-12-09', 'close'], 205.0)
            self.assertEqual(pd.read_parquet(store.stocks_dir / 'CCC.parquet').loc['2026-12-09', 'close'], 309.0)
            # BAD 保留 12-08 旧档
            self.assertEqual(list(pd.read_parquet(store.stocks_dir / 'BAD.parquet').index.strftime('%Y-%m-%d')), ['2026-12-08'])

    def test_yahoo_rate_limit_trips_breaker_skips_per_ticker_retry_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            class FakeFeed:
                def fetch_eastmoney(self, sym, start, end):
                    return _ohlcv(['2026-12-08', '2026-12-09'], [100.0, 101.0])
                def fetch_tencent(self, sym, start, end): return None
                def flush_cache(self): pass

            store = DataStore(tmp, fallback_feed=FakeFeed(), source_order=('yahoo', 'eastmoney'))
            for sym in ('S1', 'S2', 'S3'):
                _ohlcv(['2026-12-08'], [100.0]).to_parquet(store.stocks_dir / f'{sym}.parquet')

            with patch.object(store, '_last_trading_day', return_value=date(2026, 12, 9)), \
                 patch('core.data_store.yf.download', return_value=pd.DataFrame()), \
                 patch('core.data_store.yf.Ticker') as mock_ticker:
                changed = store.update(['S1', 'S2', 'S3'], start='2026-12-01', end=None)

            self.assertTrue(changed)
            self.assertTrue(store._yahoo_tripped)
            # 整批 3 只 0 返回触发熔断，禁止 8 线程逐股调用 yf.Ticker
            mock_ticker.assert_not_called()
            self.assertEqual(store._last_source_counts, {'eastmoney': 3})

    def test_cli_returns_nonzero_when_all_sources_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DataStore(tmp, source_order=('yahoo',))
            _ohlcv(['2026-12-08'], [500.0]).to_parquet(store.stocks_dir / 'SPY.parquet')
            _ohlcv(['2026-12-08'], [100.0]).to_parquet(store.stocks_dir / 'ABT.parquet')

            with patch('core.universe.get_tickers', return_value=['ABT']), \
                 patch('core.universe.refresh_missing_stock_info', return_value=0), \
                 patch('core.data_store.DataStore', return_value=store), \
                 patch.object(store, '_last_trading_day', return_value=date(2026, 12, 9)), \
                 patch('core.data_store.yf.download', return_value=pd.DataFrame()), \
                 patch('core.data_store.yf.Ticker') as mock_ticker:
                mock_ticker.return_value.history.return_value = pd.DataFrame()
                rc = run_cli(['--universe', 'sp500+ndx', '--source', 'yahoo'])

            self.assertEqual(rc, 1)

    def test_importing_core_data_store_and_web_has_zero_ib_insync(self):
        proc = subprocess.run(
            [
                sys.executable, '-c',
                (
                    'import sys, core.data_store, core.us_fallback_feed, '
                    'web.server, web.services.scheduler_svc, web.services.data_sync_svc; '
                    'assert "ib_insync" not in sys.modules'
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == '__main__':
    unittest.main()
