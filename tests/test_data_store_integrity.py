from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from core.data_store import DataStore
from tools import data_health


def candles(dates, closes):
    frame = pd.DataFrame(
        {column: closes for column in ('open', 'high', 'low', 'close')},
        index=pd.to_datetime(dates),
    )
    return frame.assign(volume=100)


class DataStoreIntegrityTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = DataStore(temp.name)
        self.path = Path(temp.name, 'stocks', 'MELI.parquet')
        self.old = candles(['2026-10-19', '2026-10-21'], [1800., 1850.])
        self.old.to_parquet(self.path)

    def test_internal_gap_and_retry_cannot_splice_a_foreign_price_scale(self):
        incoming = candles(['2026-10-19', '2026-10-20', '2026-10-21'], [110., 112., 113.])
        with patch('core.data_store.yf.download', return_value=pd.DataFrame()), \
             patch('core.data_store.yf.Ticker') as ticker:
            ticker.return_value.history.return_value = incoming
            ticker.return_value.splits = pd.Series(dtype=float)
            self.assertEqual(
                self.store._download_and_save(['MELI'], '2026-10-19', '2026-10-21'),
                (0, {'MELI'}, set()),
            )
        pd.testing.assert_frame_equal(pd.read_parquet(self.path), self.old)

    def test_duplicate_batch_candles_are_refetched_per_ticker(self):
        dates = ['2026-10-19', '2026-10-20', '2026-10-21']
        duplicated = candles(dates, [110., 112., 113.])
        batch = pd.concat({'MELI': duplicated, 'CCEP': duplicated}, axis=1)
        with patch('core.data_store.yf.download', return_value=batch), \
             patch('core.data_store.yf.Ticker') as ticker:
            histories = {'MELI': candles(dates, [1800., 1820., 1850.]), 'CCEP': duplicated}
            ticker.side_effect = lambda sym: type('Ticker', (), {'history': lambda self, **kw: histories[sym]})()
            saved, _, _ = self.store._download_and_save(['MELI', 'CCEP'], dates[0], dates[-1])
        self.assertEqual(saved, 2)
        self.assertEqual(pd.read_parquet(self.path).close.tolist(), [1800., 1820., 1850.])

    def test_append_downloads_overlap_and_preserves_existing_rows(self):
        with patch.object(self.store, '_last_trading_day', return_value=date(2026, 10, 22)):
            self.assertEqual(self.store._dl_from('MELI', '2026-10-20', '2026-10-22'), '2026-10-14')
        incoming = candles(['2026-10-21', '2026-10-22'], [1851., 1900.])
        self.assertTrue(self.store._save_update('MELI', incoming, refresh=False))
        self.assertEqual(pd.read_parquet(self.path).close.tolist(), [1800., 1850., 1900.])

    def test_large_move_needs_independent_history_request(self):
        incoming = candles(['2026-10-21', '2026-10-22'], [1850., 2600.])
        with patch('core.data_store.yf.Ticker') as ticker:
            ticker.return_value.history.return_value = candles(
                ['2026-10-21', '2026-10-22'], [1850., 1900.],
            )
            self.assertFalse(self.store._save_update('MELI', incoming, refresh=False))
            ticker.return_value.history.return_value = incoming
            self.assertTrue(self.store._save_update('MELI', incoming, refresh=False))
        self.assertEqual(pd.read_parquet(self.path).close.iloc[-1], 2600.)

    def test_invalid_candle_and_incomplete_split_rebuild_do_not_replace_cache(self):
        malformed = candles(['2026-10-21', '2026-10-22'], [1850., 1900.])
        malformed.loc['2026-10-22', 'high'] = 1500.
        self.assertFalse(self.store._save_update('MELI', malformed, refresh=True))
        split = candles(['2026-10-21', '2026-10-22'], [925., 950.])
        with patch.object(self.store, '_split_in_range', return_value=True), \
             patch('core.data_store.yf.Ticker') as ticker:
            ticker.return_value.history.return_value = split
            self.assertFalse(self.store._save_update('MELI', split, refresh=False))
            ticker.return_value.history.return_value = candles(
                ['2026-10-19', '2026-10-21', '2026-10-22'], [900., 925., 950.],
            )
            self.assertTrue(self.store._save_update('MELI', split, refresh=False))
        self.assertEqual(pd.read_parquet(self.path).close.tolist(), [900., 925., 950.])

    def test_health_checks_old_cache_and_rejects_truncated_repair(self):
        bad = candles(['2017-12-29', '2026-08-27', '2026-08-28', '2026-08-31'], [300., 1900., 109., 110.])
        bad.loc['2026-08-31', 'high'] = 100.
        bad.to_parquet(self.path)
        with patch.object(data_health, 'DATA_DIR', self.path.parent), \
             patch('tools.data_health.yf.Ticker') as ticker:
            issues = data_health._check_one_history_and_price('MELI')
            self.assertEqual({issue.category for issue in issues}, {'invalid_ohlcv', 'price_discontinuity'})
            ticker.return_value.history.return_value = candles(['2026-08-31'], [1900.])
            self.assertFalse(data_health._fix_with_yfinance('MELI'))
        pd.testing.assert_frame_equal(pd.read_parquet(self.path), bad)

    def test_penny_rounding_adjustment_and_dividend_rebuild(self):
        hive_path = self.path.parent / 'HIVE.parquet'
        old_hive = candles(['2026-10-19', '2026-10-21'], [1.42, 1.45])
        old_hive.to_parquet(hive_path)
        # 1 美分修正（1.42 -> 1.43 相对差 ~0.7% > 0.5%，但绝对差 0.01 <= 0.02），应直接允许合并
        fresh_penny = candles(['2026-10-21', '2026-10-22'], [1.46, 1.50])
        self.assertTrue(self.store._save_update('HIVE', fresh_penny, refresh=False))
        self.assertEqual(pd.read_parquet(hive_path).close.tolist(), [1.42, 1.45, 1.50])

        # 分红除息调整导致整体价格下移：存在 dividends 时允许完整重拉复权历史并校验覆盖
        div_incoming = candles(['2026-10-21', '2026-10-22'], [1800., 1840.])
        rebuilt_div = candles(['2026-10-19', '2026-10-21', '2026-10-22'], [1750., 1800., 1840.])
        with patch.object(self.store, '_split_in_range', return_value=False), \
             patch.object(self.store, '_dividend_in_range', return_value=True), \
             patch('core.data_store.yf.Ticker') as ticker:
            ticker.return_value.history.return_value = rebuilt_div
            self.assertTrue(self.store._save_update('MELI', div_incoming, refresh=False))
        self.assertEqual(pd.read_parquet(self.path).close.tolist(), [1750., 1800., 1840.])
