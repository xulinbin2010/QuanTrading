"""合并股票池与扫描生命周期回归；无网络、无订单。"""
from datetime import date
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from core import universe as u
from core.data_store import DataStore
from web.services import factor_svc as f


class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.meta_patch = patch.object(u, '_SOURCE_META', {})
        self.meta_patch.start()
        self.addCleanup(self.meta_patch.stop)

    def test_combined_deduplicates_and_never_rewrites_extras(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'extra.txt'
            path.write_text('# keep\nAAPL\nZZZ\nZZZ\n')
            before = path.read_bytes()
            with patch.object(u, '_EXTRA_TICKERS_FILE', str(path)), \
                 patch.object(u, 'get_sp500_tickers', return_value=['AAPL', 'MSFT']), \
                 patch.object(u, 'get_nasdaq100_tickers', return_value=['MSFT', 'NVDA']), \
                 patch.object(u, 'get_russell2000_tickers', return_value=['SMALL']), \
                 patch.object(u, '_SOURCE_META', {}):
                self.assertEqual(u.get_tickers('sp500+ndx+russell2000'), ['AAPL','MSFT','NVDA','SMALL','ZZZ'])
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(u.get_tickers('sp500'), ['AAPL','MSFT','ZZZ'])

    def test_missing_child_rejects_partial_combination(self):
        with patch.object(u, 'get_sp500_tickers', return_value=['A']), \
             patch.object(u, 'get_nasdaq100_tickers', return_value=[]), \
             patch.object(u, 'get_russell2000_tickers', return_value=['B']):
            with self.assertRaises(ValueError): u.get_broad_tickers()

    def test_source_cache_and_unavailable_child(self):
        with tempfile.TemporaryDirectory() as d, patch.object(u, '_UNIVERSE_CACHE_DIR', d), \
             patch.object(u, '_try_vtwo_holdings', return_value=[]), \
             patch.object(u, '_try_iwm_holdings', return_value=[]):
            u._save_universe_cache('russell2000', ['SMALL'], 'vanguard_vtwo')
            self.assertEqual(u.get_russell2000_tickers(), ['SMALL'])
            meta=u.get_universe_sources('russell2000')['russell2000']
            self.assertTrue(meta['cached']); self.assertTrue(meta['as_of'])
            self.assertEqual(meta['source'], 'vanguard_vtwo')
            Path(d,'russell2000.json').unlink()
            with self.assertRaises(ValueError): u.get_russell2000_tickers()


class PriceExtractionTests(unittest.TestCase):
    def test_single_retry_selects_requested_ticker_from_mixed_response(self):
        columns=pd.MultiIndex.from_product([['Open','High','Low','Close','Volume'],['A','B']])
        raw=pd.DataFrame([[1,9]*5],columns=columns,index=pd.date_range('2026-01-01',periods=1))
        old=pd.DataFrame([[1]*5],columns=['open','high','low','close','volume'])
        broken=raw.copy();broken.columns=[c[0].lower() for c in broken.columns]
        with self.assertRaises(pd.errors.InvalidIndexError):pd.concat([old,broken])
        result=DataStore._extract(raw,'A',1)
        self.assertTrue(result.columns.is_unique)
        self.assertEqual(result.close.iloc[0],1)
        self.assertIsNone(DataStore._extract(raw,'WRONG',1))

    def test_retry_uses_isolated_history_with_same_date_adjustment(self):
        raw=pd.DataFrame([[1]*5],columns=['Open','High','Low','Close','Volume'],
                         index=pd.date_range('2026-01-01',periods=1))
        with tempfile.TemporaryDirectory() as d, \
             patch('core.data_store.yf.download',return_value=pd.DataFrame()) as batch, \
             patch('core.data_store.yf.Ticker') as ticker:
            ticker.return_value.history.return_value=raw
            store=DataStore(d)
            saved,got,bad=store._download_and_save(['A'],'2026-01-01','2026-01-02')
            self.assertEqual((saved,got,bad),(1,{'A'},set()))
            self.assertEqual(batch.call_count,1)
            ticker.return_value.history.assert_called_once_with(
                start='2026-01-01',end='2026-01-03',auto_adjust=True,actions=False)
            self.assertTrue((Path(d)/'stocks/A.parquet').exists())

    def test_duplicate_price_columns_are_rejected_without_writing(self):
        raw=pd.DataFrame([[1]*6],columns=['Open','High','Low','Close','Close','Volume'])
        self.assertIsNone(DataStore._extract(raw,'A',1))


class ScanTests(unittest.TestCase):
    def setUp(self):
        f._scan_cache.clear(); f._scan_errors.clear(); f._scan_running.clear()
        self.tmp=tempfile.TemporaryDirectory()
        self.patch=patch.object(f,'_CACHE_DIR',Path(self.tmp.name));self.patch.start()

    def tearDown(self):
        self.patch.stop();self.tmp.cleanup()

    def test_first_request_nonblocking_failure_terminal_and_retry(self):
        entered=threading.Event(); release=threading.Event()
        def fail(*args):
            entered.set();release.wait(3);raise ValueError('source failed')
        existing = {t.ident for t in threading.enumerate()}
        with patch.object(f,'_do_scan',side_effect=fail):
            first=f.scan_factors('test',100)
            self.assertTrue(first['scanning']);self.assertTrue(entered.wait(1))
            release.set()
            # Wait on actual worker completion, not timing guesses.
            for t in threading.enumerate():
                if t.ident not in existing:t.join(3)
            result=f.scan_factors('test',100)
            self.assertFalse(result['scanning']);self.assertEqual(result['status'],'error')
            self.assertIn('source failed',result['error'])
        with patch.object(f,'_do_scan',return_value={'rows':[{'symbol':'A'}],'total':1,'universe_count':1}):
            retry=f.scan_factors('test',100,force=True)
            self.assertTrue(retry['scanning'])
            for t in threading.enumerate():
                if t.ident not in existing:t.join(3)
            ready=f.scan_factors('test',100)
            self.assertEqual(ready['status'],'ready');self.assertIsNone(ready['error'])
            self.assertEqual(ready['rows'],[{'symbol':'A'}])

    def test_failed_refresh_retains_old_and_top_is_per_request(self):
        rows=[{'symbol':str(i)} for i in range(5)]
        f._scan_cache['test']={'ts':0,'data':{'rows':rows,'total':5}}
        with patch.object(f,'_do_scan',side_effect=ValueError('failed')):
            f._run_scan('test',0)
        result=f.scan_factors('test',2)
        self.assertEqual(len(result['rows']),2);self.assertEqual(result['total'],5)
        self.assertEqual(result['status'],'error')
        self.assertEqual(len(f._scan_cache['test']['data']['rows']),5)

    def test_stale_disk_result_is_retained_after_failed_refresh(self):
        entry={'ts':0,'data':{'rows':[{'symbol':'OLD'}],'total':1,'universe_count':1}}
        f._write_file_cache('test',entry)
        f._scan_errors['test']='offline'
        result=f.scan_factors('test',100)
        self.assertEqual(result['rows'],entry['data']['rows'])
        self.assertEqual(result['status'],'error')
        self.assertFalse(result['scanning'])

    def test_scan_start_skips_holiday_instead_of_refetching_history(self):
        class Today(date):
            @classmethod
            def today(cls):return cls(2026,10,21)
        with patch.object(f,'date',Today), patch.object(u,'get_tickers',return_value=['A']), \
             patch.object(u,'get_universe_sources',return_value={}), \
             patch.object(u,'get_stock_info',return_value={}), \
             patch.object(DataStore,'get',return_value={}) as get:
            f._load_price_map('test')
            self.assertEqual(get.call_args.kwargs['start'],'2025-12-26')

    def test_missing_spy_fails_and_missing_stock_counts_uncovered(self):
        idx=pd.date_range('2026-01-01',periods=90,freq='B')
        frame=pd.DataFrame({'close':np.arange(90)+100.,'open':100.,'high':200.,'low':90.,'volume':100000.},index=idx)
        with patch.object(f,'_load_price_map',return_value=(['A','MISSING'],{'A':frame},None,{}, {})):
            with self.assertRaisesRegex(ValueError,'SPY'):f._do_scan('test',100)
        with patch.object(f,'_load_price_map',return_value=(['A','MISSING'],{'A':frame},frame.close,{}, {})), \
             patch.object(f,'get_factor_params_from_db',return_value={}), \
             patch.object(u,'get_universe_sources',return_value={}):
            result=f._do_scan('test',100)
            self.assertEqual(result['universe_count'],2)
            self.assertEqual(result['scanned_count'],1)
            self.assertEqual(result['uncovered_count'],1)
            self.assertEqual(result['coverage']['rs_score']['total'],2)
            self.assertEqual(result['coverage']['rs_score']['pct'],50)


if __name__=='__main__':unittest.main()
