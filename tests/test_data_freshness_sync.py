"""交易日历边界、DataStore 分批补数/防盘中污染、新鲜度检查与解耦扫描测试（纯离线）。"""
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from core import market_calendar as mc
from core import universe as u
from core.data_store import DataStore
from web.services import data_sync_svc, factor_svc

_ET = ZoneInfo('America/New_York')


def _make_ohlcv(dates, close_start=100.0):
    n = len(dates)
    closes = [close_start + i for i in range(n)]
    return pd.DataFrame(
        {
            'open': closes,
            'high': [c + 1.0 for c in closes],
            'low': [c - 1.0 for c in closes],
            'close': closes,
            'volume': [100_000] * n,
        },
        index=pd.to_datetime(dates),
    )


class MarketCalendarTests(unittest.TestCase):
    def test_last_closed_trading_day_cutoff_and_holidays(self):
        # 盘中（16:14 ET）回退到前一交易日；16:15 ET 起计入当日
        self.assertEqual(
            mc.last_closed_us_trading_day(datetime(2026, 7, 2, 16, 14, tzinfo=_ET)),
            date(2026, 7, 1),
        )
        self.assertEqual(
            mc.last_closed_us_trading_day(datetime(2026, 7, 2, 16, 15, tzinfo=_ET)),
            date(2026, 7, 2),
        )
        # 2026-07-03 为独立日补休（周五休市），即使 17:00 ET 也应回到 07-02
        self.assertEqual(
            mc.last_closed_us_trading_day(datetime(2026, 7, 3, 17, 0, tzinfo=_ET)),
            date(2026, 7, 2),
        )
        # 周日回到周四（跳过周末与 07-03 假日）
        self.assertEqual(
            mc.last_closed_us_trading_day(datetime(2026, 7, 5, 12, 0, tzinfo=_ET)),
            date(2026, 7, 2),
        )
        # 感恩节 2026-11-26（周四）回退 11-25（周三）
        self.assertEqual(
            mc.last_closed_us_trading_day(datetime(2026, 11, 26, 18, 0, tzinfo=_ET)),
            date(2026, 11, 25),
        )

    def test_count_trading_days_skips_weekend_and_holiday(self):
        # 2026-07-02 (Thu) -> 2026-07-07 (Tue)：跳过 7/3(假日)、7/4、7/5，仅含 7/6 和 7/7 共 2 天
        self.assertEqual(
            mc.count_us_trading_days_between(date(2026, 7, 2), date(2026, 7, 7)),
            2,
        )
        self.assertEqual(
            mc.count_us_trading_days_between(date(2026, 7, 7), date(2026, 7, 7)),
            0,
        )

    def test_market_status_phases(self):
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 3, 12, 0, tzinfo=_ET))['phase'], 'holiday')
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 4, 12, 0, tzinfo=_ET))['phase'], 'weekend')
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 6, 8, 30, tzinfo=_ET))['phase'], 'premarket')
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 6, 11, 0, tzinfo=_ET))['phase'], 'intraday')
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 6, 16, 5, tzinfo=_ET))['phase'], 'closing')
        self.assertEqual(mc.get_us_market_status(datetime(2026, 7, 6, 16, 20, tzinfo=_ET))['phase'], 'closed')


class DataStoreFreshnessAndBatchTests(unittest.TestCase):
    def test_download_and_save_blocks_intraday_bar_past_end(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            # 模拟 yfinance 吐出了 07-06（尚未收盘）的 K 线，但 end 截断在 07-02
            raw = pd.DataFrame(
                [[100, 101, 99, 100, 1000], [105, 106, 104, 105, 1000]],
                columns=['Open', 'High', 'Low', 'Close', 'Volume'],
                index=pd.to_datetime(['2026-07-02', '2026-07-06']),
            )
            with patch('core.data_store.yf.download', return_value=raw):
                saved, got, bad = store._download_and_save(['AAPL'], '2026-07-01', '2026-07-02')
            self.assertEqual((saved, got, bad), (1, {'AAPL'}, set()))
            df = pd.read_parquet(Path(d) / 'stocks' / 'AAPL.parquet')
            self.assertEqual(df.index.max().date(), date(2026, 7, 2))

            # 若只吐出未来/未收盘单根 K 线，截断后为空：不写入但也不误判退市
            raw_future = pd.DataFrame(
                [[105, 106, 104, 105, 1000]],
                columns=['Open', 'High', 'Low', 'Close', 'Volume'],
                index=pd.to_datetime(['2026-07-06']),
            )
            with patch('core.data_store.yf.download', return_value=raw_future):
                saved2, got2, bad2 = store._download_and_save(['MSFT'], '2026-07-06', '2026-07-02')
            self.assertEqual((saved2, got2, bad2), (0, {'MSFT'}, set()))
            self.assertFalse((Path(d) / 'stocks' / 'MSFT.parquet').exists())

    def test_update_batch_progress_and_cancel(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            events = []
            cancel = threading.Event()
            calls = []

            def fake_dl(syms, dl_from, end, force_refresh_recent_days=0):
                calls.append(list(syms))
                if len(calls) == 1:
                    cancel.set()
                return len(syms), set(syms), set()

            with patch.object(store, '_last_trading_day', return_value=date(2026, 7, 2)), \
                 patch.object(store, '_download_and_save', side_effect=fake_dl):
                store.update(
                    ['A', 'B', 'C', 'D', 'E'],
                    start='2026-06-01',
                    end='2026-07-02',
                    batch_size=2,
                    progress_cb=lambda p: events.append(dict(p)),
                    cancel_event=cancel,
                )

            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0], ['A', 'B'])
            self.assertEqual(events[-1]['phase'], 'cancelled')
            self.assertTrue(events[-1]['cancelled'])

    def test_inspect_freshness_distinguishes_behind_partial_and_long_stale(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            target = date(2026, 7, 7)
            _make_ohlcv(['2026-07-06', '2026-07-07']).to_parquet(store.stocks_dir / 'SPY.parquet')
            _make_ohlcv(['2026-07-07']).to_parquet(store.stocks_dir / 'NVDA.parquet')
            _make_ohlcv(['2026-07-02']).to_parquet(store.stocks_dir / 'AAPL.parquet')
            _make_ohlcv(['2025-01-10']).to_parquet(store.stocks_dir / 'DELISTED.parquet')

            with patch.object(store, '_last_trading_day', return_value=target), \
                 patch('core.data_store.get_us_market_status', return_value={'phase': 'closed', 'label': '今日已收盘'}):
                res = store.inspect_freshness(['NVDA', 'AAPL', 'DELISTED', 'NEWIPO'])
                self.assertEqual(res['status'], 'partial')
                self.assertTrue(res['needs_sync'])
                self.assertEqual(res['lag_trading_days'], 0)
                self.assertEqual(res['up_to_date_count'], 1)
                self.assertEqual(res['behind_recent_count'], 1)
                self.assertEqual(res['long_stale_count'], 1)
                self.assertEqual(res['missing_count'], 1)

                # 若仅含已最新与长期退市股，不应误触发 needs_sync
                clean = store.inspect_freshness(['NVDA', 'DELISTED'])
                self.assertEqual(clean['status'], 'up_to_date')
                self.assertFalse(clean['needs_sync'])

                # SPY 落后 2 个交易日时应判定为 behind
                _make_ohlcv(['2026-07-02']).to_parquet(store.stocks_dir / 'SPY.parquet')
                behind = store.inspect_freshness(['NVDA'])
                self.assertEqual(behind['status'], 'behind')
                self.assertEqual(behind['lag_trading_days'], 2)


class DecoupledScanAndSyncApiTests(unittest.TestCase):
    def setUp(self):
        factor_svc._scan_cache.clear()
        factor_svc._scan_errors.clear()
        factor_svc._scan_running.clear()

    def test_local_scan_never_calls_datastore_update(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            start_day = date.today() - pd.Timedelta(days=180)
            dates = pd.bdate_range(start_day, periods=90).strftime('%Y-%m-%d').tolist()
            _make_ohlcv(dates, 500.0).to_parquet(store.stocks_dir / 'SPY.parquet')
            _make_ohlcv(dates, 120.0).to_parquet(store.stocks_dir / 'NVDA.parquet')

            with patch.object(u, 'get_tickers', return_value=['NVDA']), \
                 patch.object(u, 'get_universe_sources', return_value={'sp500': {'source': 'wikipedia', 'cached': False}}), \
                 patch.object(u, 'get_stock_info', return_value={'NVDA': {'market_cap_b': 3000.0, 'industry': 'Semis'}}), \
                 patch('core.data_store.DataStore', return_value=store), \
                 patch.object(DataStore, 'update', side_effect=AssertionError('scan must not call update')):
                res = factor_svc._do_scan('sp500+ndx', 0)

            self.assertEqual(res['scanned_count'], 1)
            self.assertEqual(res['rows'][0]['symbol'], 'NVDA')
            self.assertEqual(res['rows'][0]['as_of'], dates[-1])
            self.assertEqual(res['data_as_of'], dates[-1])

    def test_cache_valid_follows_spy_sig_instead_of_wall_clock_only(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_dir = Path(d)
            with patch.object(factor_svc, '_CACHE_DIR', tmp_dir), \
                 patch.object(factor_svc, '_current_spy_sig', return_value=('2026-07-02', 111)):
                factor_svc._scan_cache['sp500+ndx'] = {
                    'ts': time.time() - 86400 * 3,   # 超过旧 TTL 1 小时，但本地数据未变
                    'spy_sig': ['2026-07-02', 111],
                    'data': {'rows': [{'symbol': 'NVDA'}], 'total': 1, 'universe_count': 1},
                }
                self.assertTrue(factor_svc._cache_valid('sp500+ndx'))

            # 一旦 SPY 本地行情发生更新，旧缓存立即失效
            with patch.object(factor_svc, '_CACHE_DIR', tmp_dir), \
                 patch.object(factor_svc, '_current_spy_sig', return_value=('2026-07-06', 222)):
                self.assertFalse(factor_svc._cache_valid('sp500+ndx'))

    def test_api_freshness_sync_and_no_ib_insync(self):
        import subprocess
        from fastapi.testclient import TestClient
        import web.server as srv

        proc = subprocess.run(
            [sys.executable, '-c', "import sys, web.server; assert 'ib_insync' not in sys.modules"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        client = TestClient(srv.app)

        fake_freshness = {
            'universe': 'sp500+ndx',
            'status': 'behind',
            'needs_sync': True,
            'local_as_of': '2026-07-02',
            'spy_date': '2026-07-02',
            'target_date': '2026-07-06',
            'lag_trading_days': 1,
            'total_symbols': 520,
            'up_to_date_count': 0,
            'behind_recent_count': 520,
            'long_stale_count': 0,
            'missing_count': 0,
            'market_status': {'phase': 'closed', 'label': '今日已收盘', 'is_trading_day': True,
                              'et_date': '2026-07-06', 'et_time': '17:00', 'latest_closed_day': '2026-07-06'},
            'sync': data_sync_svc.get_sync_status(),
        }
        with patch.object(data_sync_svc, 'get_data_freshness', return_value=fake_freshness):
            r = client.get('/api/factors/freshness?universe=sp500+ndx')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['lag_trading_days'], 1)

        with patch.object(data_sync_svc, 'start_sync', return_value={'running': True, 'phase': 'downloading', 'universe': 'sp500+ndx'}), \
             patch.object(data_sync_svc, 'get_sync_status', return_value={'running': True, 'phase': 'downloading'}), \
             patch.object(data_sync_svc, 'cancel_sync', return_value={'running': True, 'summary': '已请求取消'}):
            r_post = client.post('/api/factors/sync', json={'universe': 'sp500+ndx'})
            self.assertEqual(r_post.status_code, 200)
            self.assertTrue(r_post.json()['running'])

            r_stat = client.get('/api/factors/sync/status')
            self.assertEqual(r_stat.status_code, 200)
            self.assertEqual(r_stat.json()['phase'], 'downloading')

            r_cancel = client.post('/api/factors/sync/cancel')
            self.assertEqual(r_cancel.status_code, 200)

        r_removed_universes = client.get('/api/factors/universes')
        self.assertEqual(r_removed_universes.status_code, 404)

        for bad_u in ('sp500', 'nasdaq100'):
            self.assertEqual(client.get(f'/api/factors/scan?universe={bad_u}').status_code, 400)
            self.assertEqual(client.get(f'/api/factors/freshness?universe={bad_u}').status_code, 400)
            self.assertEqual(client.post('/api/factors/sync', json={'universe': bad_u}).status_code, 400)

        r_missing_api = client.get('/api/does-not-exist')
        self.assertEqual(r_missing_api.status_code, 404)

    def test_unfillable_symbols_turn_up_to_date_for_same_target_date(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_unfillable = Path(d) / '.sync_unfillable.json'
            fake_inspect = {
                'status': 'partial',
                'needs_sync': True,
                'local_as_of': '2026-12-04',
                'spy_date': '2026-12-04',
                'target_date': '2026-12-04',
                'lag_trading_days': 0,
                'total_symbols': 3,
                'up_to_date_count': 1,
                'behind_recent_count': 2,
                'long_stale_count': 0,
                'missing_count': 0,
                'behind_recent_symbols': ['AES', 'TECH'],
                'missing_symbols': [],
                'market_status': {'phase': 'premarket', 'label': '美股盘前'},
            }
            data_sync_svc._save_unfillable_for_date.__globals__['_UNFILLABLE_FILE']
            with patch.object(data_sync_svc, '_UNFILLABLE_FILE', tmp_unfillable), \
                 patch.object(u, 'get_tickers', return_value=['NVDA', 'AES', 'TECH']), \
                 patch.object(DataStore, 'inspect_freshness', return_value=dict(fake_inspect)):
                # 尚未标记前应提示待补齐
                before = data_sync_svc.get_data_freshness('sp500+ndx')
                self.assertEqual(before['status'], 'partial')
                self.assertTrue(before['needs_sync'])

                # 标记当期无法补齐后，当日视图转绿且暴露 unfillable_symbols
                data_sync_svc._save_unfillable_for_date('2026-12-04', {'AES', 'TECH'})
                after = data_sync_svc.get_data_freshness('sp500+ndx')
                self.assertEqual(after['status'], 'up_to_date')
                self.assertFalse(after['needs_sync'])
                self.assertEqual(after['unfillable_symbols'], ['AES', 'TECH'])
                self.assertEqual(after['unfillable_count'], 2)

                # 次日 target_date 推进后，旧标记自动失效并恢复提示待补
                next_day = dict(fake_inspect, target_date='2026-12-07', lag_trading_days=1)
                with patch.object(DataStore, 'inspect_freshness', return_value=next_day):
                    nxt = data_sync_svc.get_data_freshness('sp500+ndx')
                    self.assertTrue(nxt['needs_sync'])
                    self.assertEqual(nxt['unfillable_count'], 0)

    def test_probe_benchmark_ready_detects_nan_close(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            idx = pd.to_datetime(['2026-12-04', '2026-12-07'])
            # 单层列：12-07 有 O/H/L/V，但 Close 与 Adj Close 为 NaN
            single_df = pd.DataFrame(
                {
                    'Open': [734.11, 724.86],
                    'High': [736.20, 725.64],
                    'Low': [725.67, 718.92],
                    'Close': [728.08, float('nan')],
                    'Adj Close': [728.08, float('nan')],
                    'Volume': [53833000, 39050829],
                },
                index=idx,
            )
            with patch('core.data_store.yf.download', return_value=single_df):
                ok, reason = store.probe_benchmark_ready('2026-12-07', 'SPY')
            self.assertFalse(ok)
            self.assertIn('2026-12-07', reason or '')
            self.assertIn('Close', reason or '')

            # MultiIndex 列：同样应精准拦截 Close/Adj Close 为 NaN
            multi_cols = pd.MultiIndex.from_product([['SPY'], ['Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume']])
            multi_df = pd.DataFrame(
                [
                    [734.11, 736.20, 725.67, 728.08, 728.08, 53833000],
                    [724.86, 725.64, 718.92, float('nan'), float('nan'), 39050829],
                ],
                index=idx,
                columns=multi_cols,
            )
            with patch('core.data_store.yf.download', return_value=multi_df):
                ok2, reason2 = store.probe_benchmark_ready('2026-12-07', 'SPY')
            self.assertFalse(ok2)
            self.assertIn('2026-12-07', reason2 or '')
            self.assertIn('Close', reason2 or '')

    def test_probe_benchmark_ready_detects_missing_target_date_and_valid_bar(self):
        with tempfile.TemporaryDirectory() as d:
            store = DataStore(d)
            only_04 = pd.DataFrame(
                {
                    'Open': [734.11],
                    'High': [736.20],
                    'Low': [725.67],
                    'Close': [728.08],
                    'Adj Close': [728.08],
                    'Volume': [53833000],
                },
                index=pd.to_datetime(['2026-12-04']),
            )
            with patch('core.data_store.yf.download', return_value=only_04):
                ok, reason = store.probe_benchmark_ready('2026-12-07', 'SPY')
            self.assertFalse(ok)
            self.assertIn('2026-12-04', reason or '')

            full_07 = pd.DataFrame(
                {
                    'Open': [734.11, 724.86],
                    'High': [736.20, 725.64],
                    'Low': [725.67, 718.92],
                    'Close': [728.08, 721.14],
                    'Adj Close': [728.08, 721.14],
                    'Volume': [53833000, 39050829],
                },
                index=pd.to_datetime(['2026-12-04', '2026-12-07']),
            )
            with patch('core.data_store.yf.download', return_value=full_07):
                ok_valid, err_valid = store.probe_benchmark_ready('2026-12-07', 'SPY')
            self.assertTrue(ok_valid)
            self.assertIsNone(err_valid)

    def test_run_sync_worker_fails_fast_when_benchmark_not_ready(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_unfillable = Path(d) / '.sync_unfillable.json'
            store = DataStore(d)
            pre_inspect = {
                'status': 'behind',
                'needs_sync': True,
                'local_as_of': '2026-12-04',
                'spy_date': '2026-12-04',
                'target_date': '2026-12-07',
                'lag_trading_days': 1,
                'total_symbols': 2,
                'up_to_date_count': 0,
                'behind_recent_symbols': ['AAPL', 'NVDA'],
                'missing_symbols': [],
            }
            data_sync_svc._cancel_event.clear()
            with patch.object(data_sync_svc, '_UNFILLABLE_FILE', tmp_unfillable), \
                 patch.object(u, 'get_tickers', return_value=['AAPL', 'NVDA']), \
                 patch('web.services.data_sync_svc._data_store.DataStore', return_value=store), \
                 patch.object(store, 'inspect_freshness', return_value=pre_inspect), \
                 patch.object(store, 'probe_benchmark_ready', return_value=(False, 'Yahoo Finance 尚未发布 2026-12-07 日线收盘价（SPY Close/Adj Close 为空），请稍后重试')), \
                 patch.object(store, 'update', side_effect=AssertionError('should fail fast before DataStore.update')):
                data_sync_svc._run_sync_worker('sp500+ndx', False, 0)

            st = data_sync_svc.get_sync_status()
            self.assertFalse(st['running'])
            self.assertEqual(st['phase'], 'error')
            self.assertIsNone(st['summary'])
            self.assertIn('2026-12-07', st['error'] or '')
            self.assertFalse(tmp_unfillable.exists())

    def test_unfillable_guard_blocks_mass_poisoning_and_ignores_when_spy_behind(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_unfillable = Path(d) / '.sync_unfillable.json'
            syms_500 = [f'S{i:03d}' for i in range(500)]
            behind_100 = syms_500[:100]

            # 1) spy_ok=False 时，即使历史误写满 .sync_unfillable.json，get_data_freshness 也必须忽略
            with patch.object(data_sync_svc, '_UNFILLABLE_FILE', tmp_unfillable):
                data_sync_svc._save_unfillable_for_date('2026-12-07', set(syms_500))
                behind_inspect = {
                    'status': 'behind',
                    'needs_sync': True,
                    'local_as_of': '2026-12-04',
                    'spy_date': '2026-12-04',
                    'target_date': '2026-12-07',
                    'lag_trading_days': 1,
                    'total_symbols': 500,
                    'up_to_date_count': 0,
                    'behind_recent_count': 500,
                    'long_stale_count': 0,
                    'missing_count': 0,
                    'behind_recent_symbols': syms_500,
                    'missing_symbols': [],
                }
                with patch.object(u, 'get_tickers', return_value=syms_500), \
                     patch.object(DataStore, 'inspect_freshness', return_value=dict(behind_inspect)):
                    res = data_sync_svc.get_data_freshness('sp500+ndx')
                    self.assertEqual(res['unfillable_count'], 0)
                    self.assertEqual(res['unfillable_symbols'], [])
                    self.assertTrue(res['needs_sync'])

            # 2) spy_ok=True 但仍大面积滞后（100/500 只）时，_run_sync_worker 禁止写入 .sync_unfillable.json
            tmp_unfillable.unlink(missing_ok=True)
            store = DataStore(d)
            post_inspect = {
                'status': 'partial',
                'needs_sync': True,
                'local_as_of': '2026-12-07',
                'spy_date': '2026-12-07',
                'target_date': '2026-12-07',
                'lag_trading_days': 0,
                'total_symbols': 500,
                'up_to_date_count': 400,
                'behind_recent_count': 100,
                'long_stale_count': 0,
                'missing_count': 0,
                'behind_recent_symbols': behind_100,
                'missing_symbols': [],
            }
            data_sync_svc._cancel_event.clear()
            with patch.object(data_sync_svc, '_UNFILLABLE_FILE', tmp_unfillable), \
                 patch.object(u, 'get_tickers', return_value=syms_500), \
                 patch.object(u, 'refresh_missing_stock_info', return_value=0), \
                 patch.object(factor_svc, 'invalidate_cache'), \
                 patch('web.services.data_sync_svc._data_store.DataStore', return_value=store), \
                 patch.object(store, 'inspect_freshness', return_value=dict(post_inspect)), \
                 patch.object(store, 'update', return_value=True):
                data_sync_svc._run_sync_worker('sp500+ndx', False, 0)

            st = data_sync_svc.get_sync_status()
            self.assertEqual(st['phase'], 'done')
            self.assertFalse(tmp_unfillable.exists())
            self.assertIn('仍有 100 只待补齐', st['summary'] or '')


if __name__ == '__main__':
    unittest.main()
