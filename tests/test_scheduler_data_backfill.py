"""任务调度集中化与停服多日/空洞 K 线补齐回归测试（纯离线）。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.cn_data_store import AStockDataStore
from core.data_store import DataStore
from core.database import Database
from tools import data_health
from web.api.scheduler import router as scheduler_router
from web.services import cn_sync_svc, scheduler_svc


def _ohlcv(dates: list[str], start_price: float = 100.0) -> pd.DataFrame:
    closes = [start_price + i for i in range(len(dates))]
    return pd.DataFrame(
        {
            'open': closes,
            'high': [c + 1.0 for c in closes],
            'low': [c - 1.0 for c in closes],
            'close': closes,
            'volume': [100_000.0] * len(dates),
        },
        index=pd.to_datetime(dates),
    )


class USDataStoreBackfillTests(unittest.TestCase):
    def test_update_backfills_internal_gap_and_trailing_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DataStore(tmp)
            # SPY 具备完整 5 个交易日
            spy_dates = ['2026-10-19', '2026-10-20', '2026-10-21', '2026-10-22', '2026-10-23']
            _ohlcv(spy_dates, 500.0).to_parquet(store.stocks_dir / 'SPY.parquet')

            # AAPL 末日已最新，但中间缺失 10-21（内部空洞）
            _ohlcv(['2026-10-19', '2026-10-20', '2026-10-22', '2026-10-23'], 200.0).to_parquet(
                store.stocks_dir / 'AAPL.parquet'
            )
            # MSFT 服务关机导致落后 3 个交易日
            _ohlcv(['2026-10-19', '2026-10-20'], 400.0).to_parquet(
                store.stocks_dir / 'MSFT.parquet'
            )
            # NEWIPO 2026-10-19 才上市，已完整，backfill_history=False 不应重复重拉
            _ohlcv(spy_dates, 50.0).to_parquet(store.stocks_dir / 'NEWIPO.parquet')

            # 构造与旧值重叠一致的完整补齐数据（注意 AAPL 缺 10-21，所以原 10-22=202, 10-23=203）
            full_frames = {
                'AAPL': pd.DataFrame(
                    {
                        'open': [200., 201., 201.5, 202., 203.],
                        'high': [201., 202., 202.5, 203., 204.],
                        'low': [199., 200., 200.5, 201., 202.],
                        'close': [200., 201., 201.5, 202., 203.],
                        'volume': [100_000.] * 5,
                    },
                    index=pd.to_datetime(spy_dates),
                ),
                'MSFT': _ohlcv(spy_dates, 400.0),
            }

            called_syms: list[list[str]] = []

            def fake_download(syms, start, end, **kw):
                called_syms.append(list(syms))
                if len(syms) == 1:
                    return full_frames[syms[0]].rename(columns=str.title)
                return pd.concat(
                    {s: full_frames[s].rename(columns=str.title) for s in syms},
                    axis=1,
                )

            with patch.object(store, '_last_trading_day', return_value=date(2026, 10, 23)), \
                 patch('core.data_store.yf.download', side_effect=fake_download):
                changed = store.update(
                    ['AAPL', 'MSFT', 'NEWIPO', 'SPY'],
                    start='2022-01-01',
                    end=None,
                    check_gaps=True,
                    backfill_history=False,
                )

            self.assertTrue(changed)
            flat_called = {s for grp in called_syms for s in grp}
            self.assertIn('AAPL', flat_called)
            self.assertIn('MSFT', flat_called)
            self.assertNotIn('NEWIPO', flat_called)

            aapl = pd.read_parquet(store.stocks_dir / 'AAPL.parquet')
            msft = pd.read_parquet(store.stocks_dir / 'MSFT.parquet')
            self.assertEqual([d.strftime('%Y-%m-%d') for d in aapl.index], spy_dates)
            self.assertEqual([d.strftime('%Y-%m-%d') for d in msft.index], spy_dates)

    def test_update_respects_max_symbols_and_skip_stale_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DataStore(tmp)
            # A_RECENT 仅落后 1 天（10-22），B_OLDER 落后 3 天（10-20），C_STALE 落后超过 30 天（08-01），D_MISSING 无文件
            _ohlcv(['2026-10-21', '2026-10-22'], 100.0).to_parquet(store.stocks_dir / 'A_RECENT.parquet')
            _ohlcv(['2026-10-19', '2026-10-20'], 100.0).to_parquet(store.stocks_dir / 'B_OLDER.parquet')
            _ohlcv(['2026-07-31', '2026-08-01'], 100.0).to_parquet(store.stocks_dir / 'C_STALE.parquet')

            called_syms: list[str] = []

            def fake_download(syms, start, end, **kw):
                called_syms.extend(syms)
                full = _ohlcv(['2026-10-19', '2026-10-20', '2026-10-21', '2026-10-22', '2026-10-23'], 100.0)
                if len(syms) == 1:
                    return full.rename(columns=str.title)
                return pd.concat({s: full.rename(columns=str.title) for s in syms}, axis=1)

            with patch.object(store, '_last_trading_day', return_value=date(2026, 10, 23)), \
                 patch('core.data_store.yf.download', side_effect=fake_download):
                store.update(
                    ['C_STALE', 'D_MISSING', 'B_OLDER', 'A_RECENT'],
                    start='2026-10-01',
                    end=None,
                    max_symbols=2,
                    skip_stale_days=30,
                )

            # C_STALE 落后超 30 天被跳过；剩余 3 只中按最近活跃度优先取 A_RECENT 与 B_OLDER（最多 2 只）
            self.assertEqual(set(called_syms), {'A_RECENT', 'B_OLDER'})
            self.assertNotIn('C_STALE', called_syms)
            self.assertNotIn('D_MISSING', called_syms)


class CNDataStoreBackfillTests(unittest.TestCase):
    def test_cn_clips_intraday_bar_and_fills_internal_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AStockDataStore(tmp)
            bench_dates = [
                date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3),
                date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8),
            ]
            # 本地个股缺中间 12-03 且未包含盘中 12-09
            local_df = _ohlcv(['2026-12-01', '2026-12-02', '2026-12-04', '2026-12-07', '2026-12-08'], 20.0)
            store._save_local('300750', local_df)

            # 模拟 akshare 返回含 12-03 补全以及未收盘的 12-09 盘中 K 线
            upstream = pd.DataFrame(
                {
                    'open': [20., 21., 21.5, 22., 23., 24., 99.],
                    'high': [21., 22., 22.5, 23., 24., 25., 100.],
                    'low': [19., 20., 20.5, 21., 22., 23., 98.],
                    'close': [20., 21., 21.5, 22., 23., 24., 99.],
                    'volume': [50_000.] * 7,
                },
                index=pd.to_datetime([
                    '2026-12-01', '2026-12-02', '2026-12-03',
                    '2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09',
                ]),
            )

            with patch('core.cn_data_store.latest_cn_closed_trading_day', return_value=date(2026, 12, 8)), \
                 patch.object(store, '_download_stock', return_value=upstream):
                res = store.get(
                    ['300750'],
                    start='2022-01-01',
                    min_rows=1,
                    auto_update=True,
                    reference_dates=set(bench_dates),
                    check_gaps=True,
                    backfill_history=False,
                )

            self.assertIn('300750', res)
            saved = store._load_local('300750')
            assert saved is not None
            saved_dates = [d.date() for d in saved.index]
            # 12-03 中间空洞已补回，12-09 盘中未收盘 K 线被严格截断
            self.assertEqual(saved_dates, bench_dates)
            self.assertNotIn(date(2026, 12, 9), saved_dates)

    def test_cn_known_historical_suspension_gap_not_redownloaded_and_unfillable_exempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AStockDataStore(tmp)
            bench_dates = [
                date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3),
                date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8),
            ]
            # 基准指数最新至 12-08
            store._save_local('_idx_HS300', _ohlcv([d.isoformat() for d in bench_dates], 3800.0))
            # 600001 在 12-03 历史停牌（上游也无 12-03）
            df_gap = _ohlcv(['2026-12-01', '2026-12-02', '2026-12-04', '2026-12-07', '2026-12-08'], 10.0)
            store._save_local('600001', df_gap)
            # 603778 在 12-08 当日临时停牌（最新仅 12-07）
            store._save_local('603778', _ohlcv(['2026-12-01', '2026-12-07'], 12.0))
            # 000016 长期停牌 > 30 天
            store._save_local('000016', _ohlcv(['2026-09-01', '2026-09-03'], 5.0))

            calls = []

            def fake_dl(code, start, **_kwargs):
                calls.append(code)
                return df_gap

            with patch('core.cn_data_store.latest_cn_closed_trading_day', return_value=date(2026, 12, 8)), \
                 patch.object(store, '_download_stock', side_effect=fake_dl):
                # 第一次检查会拉取验证 12-03 空洞并记入 .cn_known_gaps.json
                store._update_one('600001', '2022-01-01', reference_dates=set(bench_dates), check_gaps=True)
                self.assertEqual(calls, ['600001'])
                # 第二次直接跳过已确认的历史停牌日，不再重复请求上游
                store._update_one('600001', '2022-01-01', reference_dates=set(bench_dates), check_gaps=True)
                self.assertEqual(calls, ['600001'])

            # 验证新鲜度：long_stale (000016) 不计入 needs_sync；603778 登记当期停牌豁免后整板变为 up_to_date
            tmp_unfillable = Path(tmp) / '.cn_sync_unfillable.json'
            with patch.object(cn_sync_svc, '_UNFILLABLE_FILE', tmp_unfillable), \
                 patch.object(cn_sync_svc, 'AStockDataStore', return_value=store), \
                 patch.object(cn_sync_svc, 'get_cn_tickers', return_value=['600001', '603778', '000016']), \
                 patch.object(cn_sync_svc, 'latest_cn_closed_trading_day', return_value=date(2026, 12, 8)):
                before = cn_sync_svc.get_cn_freshness('main')
                self.assertTrue(before['needs_sync'])
                self.assertEqual(before['behind_recent_count'], 1)
                self.assertEqual(before['long_stale_count'], 1)

                recorded = cn_sync_svc.record_cn_unfillable_after_sync('main', store=store)
                self.assertEqual(recorded, ['603778'])

                after = cn_sync_svc.get_cn_freshness('main')
                self.assertFalse(after['needs_sync'])
                self.assertEqual(after['status'], 'up_to_date')
                self.assertEqual(after['unfillable_symbols'], ['603778'])
                self.assertEqual(after['long_stale_symbols'], ['000016'])

                # 下一个交易日（12-09）豁免自动失效，重新提示待补
                with patch.object(cn_sync_svc, 'latest_cn_closed_trading_day', return_value=date(2026, 12, 9)):
                    next_day = cn_sync_svc.get_cn_freshness('main')
                    self.assertTrue(next_day['needs_sync'])


class DataHealthOfflineTests(unittest.TestCase):
    def test_staleness_detects_lag_even_when_spy_is_equally_stale_and_clips_intraday(self):
        with tempfile.TemporaryDirectory() as tmp:
            stocks_dir = Path(tmp) / 'stocks'
            stocks_dir.mkdir(parents=True)
            # 服务停了 2 个交易日，SPY 和 AAPL 都停在 12-04（当前最近已收盘为 12-08）
            _ohlcv(['2026-12-03', '2026-12-04'], 500.0).to_parquet(stocks_dir / 'SPY.parquet')
            _ohlcv(['2026-12-03', '2026-12-04'], 200.0).to_parquet(stocks_dir / 'AAPL.parquet')

            with patch.object(data_health, 'DATA_DIR', stocks_dir), \
                 patch('core.market_calendar.last_closed_us_trading_day', return_value=date(2026, 12, 8)):
                issues = data_health.check_staleness(['SPY', 'AAPL'])
            self.assertEqual({i.symbol for i in issues}, {'SPY', 'AAPL'})
            self.assertTrue(all(i.category == 'stale' for i in issues))

            # 修复时如果上游吐出未收盘的 12-09，应严格截断到 12-08
            upstream_with_intraday = _ohlcv(
                ['2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09'],
                200.0,
            ).rename(columns=str.title)
            with patch.object(data_health, 'DATA_DIR', stocks_dir), \
                 patch.object(DataStore, '_last_trading_day', return_value=date(2026, 12, 8)), \
                 patch('tools.data_health.yf.Ticker') as ticker:
                ticker.return_value.history.return_value = upstream_with_intraday
                ok = data_health._fix_with_yfinance('AAPL')
            self.assertTrue(ok)
            fixed = pd.read_parquet(stocks_dir / 'AAPL.parquet')
            self.assertEqual(fixed.index.max().date(), date(2026, 12, 8))


class SchedulerServiceReliabilityTests(unittest.TestCase):
    def _make_svc(self, db_path: str) -> scheduler_svc.SchedulerService:
        svc = scheduler_svc.SchedulerService()
        with patch('core.database.config.DB_PATH', db_path):
            db = Database()
            db.connect()
        svc._local.db = db
        return svc

    def test_reap_zombie_excludes_active_runs_and_recovers_on_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'test.db')
            with patch('core.database.config.DB_PATH', db_path):
                db = Database()
                db.connect()
            db.upsert_task('t1', 'T1', 'echo 1', '0 7 * * *', False)
            db.upsert_task('t2', 'T2', 'echo 2', '0 7 * * *', False)
            r1 = db.start_task_run('t1')
            r2 = db.start_task_run('t2')
            # 模拟两条都很久前启动
            db.cursor.execute("UPDATE task_runs SET started_at = '2026-01-01 00:00:00'")

            # 排除 r1（仍在跑的活跃子进程），只清理 r2
            reaped = db.reap_zombie_runs(timeout_minutes=60, exclude_run_ids={r1})
            self.assertEqual(reaped, 1)
            statuses = {r[0]: r[5] for r in db.get_task_runs(limit=10)}
            self.assertEqual(statuses[r1], 'running')
            self.assertEqual(statuses[r2], 'failed')

            # 服务启动恢复（timeout_minutes=0）清理剩余僵尸 r1
            reaped_boot = db.reap_zombie_runs(timeout_minutes=0)
            self.assertEqual(reaped_boot, 1)
            statuses2 = {r[0]: r[5] for r in db.get_task_runs(limit=10)}
            self.assertEqual(statuses2[r1], 'failed')

    def test_clean_logs_removes_older_than_3_calendar_days_and_orphan_task_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'test.db')
            with patch('core.database.config.DB_PATH', db_path):
                db = Database()
                db.connect()
            db.upsert_task('data_update', '美股补齐', 'echo 1', '15 6 * * 2-6', True)
            db.upsert_task('deprecated_job', '已下线', 'echo 2', '0 5 * * *', False)

            r_old = db.start_task_run('data_update')
            db.finish_task_run(r_old, 0, 'old')
            db.cursor.execute("UPDATE task_runs SET started_at = '2026-12-06 23:59:00' WHERE id = ?", (r_old,))

            r_recent = db.start_task_run('data_update')
            db.finish_task_run(r_recent, 0, 'recent')
            db.cursor.execute("UPDATE task_runs SET started_at = '2026-12-07 00:05:00' WHERE id = ?", (r_recent,))

            r_running_old = db.start_task_run('data_update')
            db.cursor.execute("UPDATE task_runs SET started_at = '2026-12-01 00:00:00' WHERE id = ?", (r_running_old,))

            r_orphan = db.start_task_run('deprecated_job')
            db.finish_task_run(r_orphan, 0, 'orphan')
            db.cursor.execute("UPDATE task_runs SET started_at = '2026-12-09 05:00:00' WHERE id = ?", (r_orphan,))
            # 下线删除该任务定义，留下孤儿执行记录
            db.delete_task('deprecated_job')

            from datetime import datetime as _dt
            from zoneinfo import ZoneInfo
            fake_now = _dt(2026, 12, 9, 15, 20, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
            with patch('core.database.datetime') as mock_dt:
                mock_dt.now.return_value = fake_now
                deleted_old = db.delete_old_task_runs(days=3, dry_run=False)
            self.assertEqual(deleted_old, 1)

            deleted_orphan = db.delete_orphan_task_runs(dry_run=False)
            self.assertEqual(deleted_orphan, 1)

            remaining = {r[0] for r in db.get_task_runs(limit=20)}
            self.assertEqual(remaining, {r_recent, r_running_old})

    def test_seed_defaults_migrates_legacy_data_update_and_preserves_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'test.db')
            svc = self._make_svc(db_path)
            db = svc._get_db()
            # 写入旧默认命令与已启用状态、旧 cron 以及已下线任务
            db.upsert_task(
                'data_update',
                '历史数据更新',
                f'{scheduler_svc.PYTHON} -m core.data_store --universe sp500',
                '15 6 * * 2-6',
                True,
            )
            db.upsert_task(
                'risk_snapshot',
                '风险快照预热（温度计 + 美股杠杆压力）',
                f'{scheduler_svc.PYTHON} -m web.services.risk_svc --refresh',
                '25 6 * * 2-6',
                True,
            )
            db.upsert_task(
                'cn_data_update',
                'A股分板块行情更新（主板/创业板/科创板）',
                f'{scheduler_svc.PYTHON} -m core.cn_data_store --board all',
                '40 15 * * 1-5',
                True,
            )
            db.upsert_task(
                'paper_trader',
                '本地模拟盘（收盘后自动调仓）',
                f'{scheduler_svc.PYTHON} -m web.services.paper_portfolio_svc --step',
                '30 6 * * 2-6',
                True,
            )
            db.upsert_task('ib_morning_entries', 'IB 早盘买入', 'echo ib', '15 10 * * 1-5', False)
            db.upsert_task('sp500_scanner', '选股扫描', 'echo scan', '0 6 * * 2-6', True)
            db.upsert_task('market_scan', '市场扫描预热', 'echo mkt', '45 8 * * 1-5', False)
            db.upsert_task('my_custom', '我的自定义任务', 'echo custom', '0 9 * * 1-5', True)

            svc._seed_defaults()
            tasks = {r[0]: r for r in db.get_tasks()}

            # 已下线任务被自动清理，自定义任务完好保留
            for dep in ('ib_morning_entries', 'sp500_scanner', 'market_scan'):
                self.assertNotIn(dep, tasks)
            self.assertIn('my_custom', tasks)

            # 8 个核心预设任务齐全且命令/cron 升级正确、enabled 保持
            self.assertEqual(
                set(tasks.keys()) - {'my_custom'},
                {
                    'data_update',
                    'risk_snapshot',
                    'russell2000_data_update',
                    'cn_data_update',
                    'cn_paper_trader',
                    'data_health_check',
                    'paper_trader',
                    'log_cleanup',
                },
            )
            self.assertIn('--universe sp500+ndx', tasks['data_update'][2])
            self.assertIn('--include-key-etfs', tasks['data_update'][2])
            self.assertIn('--check-gaps', tasks['data_update'][2])
            self.assertEqual(tasks['data_update'][3], '0 7 * * 2-6')
            self.assertEqual(bool(tasks['data_update'][4]), True)

            self.assertEqual(tasks['risk_snapshot'][3], '10 7 * * 2-6')
            self.assertEqual(bool(tasks['risk_snapshot'][4]), True)

            self.assertIn('--universe russell2000', tasks['russell2000_data_update'][2])
            self.assertIn('--max-symbols 220', tasks['russell2000_data_update'][2])
            self.assertEqual(tasks['russell2000_data_update'][3], '0 8-17 * * 2-6')

            self.assertIn('--check-gaps', tasks['cn_data_update'][2])
            self.assertEqual(tasks['cn_data_update'][3], '35 15 * * 1-5')
            self.assertEqual(bool(tasks['cn_data_update'][4]), True)

            self.assertIn('lab_svc --step --market cn --no-update', tasks['cn_paper_trader'][2])
            self.assertEqual(tasks['cn_paper_trader'][3], '50 15 * * 1-5')
            self.assertEqual(bool(tasks['cn_paper_trader'][4]), True)

            self.assertIn('lab_svc --step --market us --no-update', tasks['paper_trader'][2])
            self.assertEqual(tasks['paper_trader'][3], '15 7 * * 2-6')
            self.assertEqual(bool(tasks['paper_trader'][4]), True)

    def test_run_now_dedup_and_cancel_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'test.db')
            with patch('core.database.config.DB_PATH', db_path):
                svc = self._make_svc(db_path)
                db = svc._get_db()
                cmd = f'{sys.executable} -c "import time; print(\'started\', flush=True); time.sleep(30)"'
                db.upsert_task('long_job', 'Long Job', cmd, '0 7 * * *', False)

                first = svc.run_now('long_job')
                self.assertEqual(first['status'], 'triggered')
                second = svc.run_now('long_job')
                self.assertEqual(second['status'], 'already_running')
                self.assertEqual(second['run_id'], first['run_id'])

                # 等子进程真正起起来后再取消
                deadline = time.monotonic() + 5.0
                while first['run_id'] not in svc._active_procs and time.monotonic() < deadline:
                    time.sleep(0.05)

                cancelled = svc.cancel_task('long_job')
                self.assertEqual(cancelled['status'], 'cancelling')

                # 等后台线程清理结束
                deadline = time.monotonic() + 5.0
                while 'long_job' in svc._active_tasks and time.monotonic() < deadline:
                    time.sleep(0.05)

                self.assertNotIn('long_job', svc._active_tasks)
                log_text = db.get_run_log(first['run_id'])
                self.assertIn('[CANCELLED]', log_text)

    def test_scheduler_api_data_status_and_cancel_routes(self):
        app = FastAPI()
        app.include_router(scheduler_router)
        client = TestClient(app)

        fake_status = {
            'us': {'status': 'up_to_date', 'needs_sync': False, 'local_as_of': '2026-12-08'},
            'cn': {'boards': {}, 'needs_sync': False, 'max_lag_trading_days': 0},
            'running_data_tasks': {},
        }
        with patch('web.api.scheduler.get_scheduler') as get_s:
            get_s.return_value.get_data_status.return_value = fake_status
            get_s.return_value.cancel_task.return_value = {'task_id': 'data_update', 'status': 'not_running'}

            r1 = client.get('/api/scheduler/data-status')
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json()['us']['status'], 'up_to_date')

            r2 = client.post('/api/scheduler/tasks/data_update/cancel')
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()['status'], 'not_running')

    def test_scheduler_market_isolation_for_tasks_runs_and_data_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'market_iso.db')
            svc = self._make_svc(db_path)
            svc._seed_defaults()

            # 分别新增美股与 A 股自定义任务
            svc.upsert_task('custom_us_job', '美股自定义', 'echo us', '0 8 * * 2-6', False, market='us')
            svc.upsert_task('custom_cn_job', 'A股自定义', 'echo cn', '0 16 * * 1-5', False, market='cn')

            us_ids = {t['task_id'] for t in svc.get_tasks(market='us')}
            cn_ids = {t['task_id'] for t in svc.get_tasks(market='cn')}

            self.assertIn('data_update', us_ids)
            self.assertIn('paper_trader', us_ids)
            self.assertIn('custom_us_job', us_ids)
            self.assertIn('log_cleanup', us_ids)
            self.assertNotIn('cn_data_update', us_ids)
            self.assertNotIn('cn_paper_trader', us_ids)
            self.assertNotIn('custom_cn_job', us_ids)

            self.assertIn('cn_data_update', cn_ids)
            self.assertIn('cn_paper_trader', cn_ids)
            self.assertIn('custom_cn_job', cn_ids)
            self.assertIn('log_cleanup', cn_ids)
            self.assertNotIn('data_update', cn_ids)
            self.assertNotIn('paper_trader', cn_ids)
            self.assertNotIn('custom_us_job', cn_ids)

            # 执行记录按市场严格隔离（公共 log_cleanup 两侧可见）
            db = svc._get_db()
            r_us = db.start_task_run('data_update')
            db.finish_task_run(r_us, 0, 'ok')
            r_cn = db.start_task_run('cn_data_update')
            db.finish_task_run(r_cn, 0, 'ok')
            r_common = db.start_task_run('log_cleanup')
            db.finish_task_run(r_common, 0, 'ok')

            us_run_ids = {r['task_id'] for r in svc.get_runs(market='us')}
            cn_run_ids = {r['task_id'] for r in svc.get_runs(market='cn')}
            self.assertEqual(us_run_ids, {'data_update', 'log_cleanup'})
            self.assertEqual(cn_run_ids, {'cn_data_update', 'log_cleanup'})

            # data-status 按需隔离：查 CN 绝不调用 US freshness，查 US 绝不调用 CN freshness
            with patch('web.services.data_sync_svc.get_data_freshness') as mock_us, \
                 patch('web.services.cn_sync_svc.get_cn_freshness') as mock_cn:
                mock_us.return_value = {'status': 'up_to_date', 'needs_sync': False}
                mock_cn.return_value = {'status': 'up_to_date', 'needs_sync': False, 'lag_trading_days': 0}

                svc._active_tasks['data_update'] = 101
                svc._active_tasks['cn_data_update'] = 202

                res_cn = svc.get_data_status(market='cn')
                self.assertIsNone(res_cn['us'])
                self.assertIsNotNone(res_cn['cn'])
                self.assertEqual(res_cn['running_data_tasks'], {'cn_data_update': 202})
                mock_us.assert_not_called()
                self.assertEqual(mock_cn.call_count, 3)

                mock_us.reset_mock()
                mock_cn.reset_mock()

                res_us = svc.get_data_status(market='us')
                self.assertIsNotNone(res_us['us'])
                self.assertIsNone(res_us['cn'])
                self.assertEqual(res_us['running_data_tasks'], {'data_update': 101})
                mock_us.assert_called_once()
                mock_cn.assert_not_called()

            # API 非法 market 参数返回 400
            app = FastAPI()
            app.include_router(scheduler_router)
            client = TestClient(app)
            with patch('core.database.config.DB_PATH', db_path), \
                 patch('web.api.scheduler.get_scheduler', return_value=svc):
                self.assertEqual(client.get('/api/scheduler/tasks?market=jp').status_code, 400)
                self.assertEqual(client.get('/api/scheduler/data-status?market=jp').status_code, 400)
                self.assertEqual(client.get('/api/scheduler/runs?market=jp').status_code, 400)
                r_tasks = client.get('/api/scheduler/tasks?market=cn')
                self.assertEqual(r_tasks.status_code, 200)
                self.assertEqual({t['task_id'] for t in r_tasks.json()}, cn_ids)

                # 非法 cron 入库前拦截返回 400
                r_bad_cron = client.post('/api/scheduler/tasks', json={
                    'task_id': 'bad_cron_job',
                    'name': 'Bad',
                    'command': 'echo 1',
                    'cron_expr': 'not a cron',
                    'enabled': True,
                })
                self.assertEqual(r_bad_cron.status_code, 400)

    def test_security_guards_for_cache_path_and_comparison_vix(self):
        from web.api import comparison as comparison_api
        from web.api import factors as factors_api

        app = FastAPI()
        app.include_router(factors_api.router)
        app.include_router(comparison_api.router)
        client = TestClient(app)

        # 路径遍历删除缓存返回 400
        self.assertEqual(client.delete('/api/factors/cache?universe=../../etc/passwd').status_code, 400)
        # 股票对比禁止 ^VIX 与非法日期
        self.assertEqual(client.get('/api/compare?symbols=NVDA,^VIX&start=2025-01-01').status_code, 400)
        self.assertEqual(client.get('/api/compare?symbols=NVDA,SPY&start=bad-date').status_code, 400)


class ConfigApiTests(unittest.TestCase):
    def test_config_get_put_and_reload_support_bool_and_list(self):
        from web.api import config as config_api

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, 'cfg.db')
            with patch('core.database.config.DB_PATH', db_path), \
                 patch('config.DB_PATH', db_path):
                tmp_db = Database()
                tmp_db.connect()
                app = FastAPI()
                app.include_router(config_api.router)
                client = TestClient(app)

                with patch.object(config_api, '_db', tmp_db):
                    r_get = client.get('/api/config')
                    self.assertEqual(r_get.status_code, 200)
                    keys = {p['key'] for p in r_get.json()['strategy']}
                    self.assertIn('MAX_POSITIONS', keys)
                    self.assertIn('FUND_FILTER_ENABLED', keys)
                    self.assertIn('DENY_INDUSTRIES', keys)
                    self.assertIn('MSS_BEAR_MAX_POS', keys)
                    # 已隐藏的因子开关与旧实盘参数不应出现在系统配置页
                    self.assertFalse(any(k.startswith('FACTOR_') for k in keys))
                    self.assertNotIn('INTRADAY_MAX_GAP_UP', keys)

                    # 保存 int / bool(false) / list，验证不再触发 _init_globals AttributeError
                    r_put = client.put('/api/config', json={'params': [
                        {'key': 'MAX_POSITIONS', 'value': '5'},
                        {'key': 'FUND_FILTER_ENABLED', 'value': 'false'},
                        {'key': 'DENY_INDUSTRIES', 'value': 'Software, Tobacco'},
                    ]})
                    self.assertEqual(r_put.status_code, 200)
                    self.assertEqual(r_put.json()['updated'], 3)

                    r_after = client.get('/api/config').json()['strategy']
                    val_map = {p['key']: p['value'] for p in r_after}
                    self.assertEqual(val_map['MAX_POSITIONS'], '5')
                    self.assertEqual(val_map['FUND_FILTER_ENABLED'], 'false')
                    self.assertEqual(val_map['DENY_INDUSTRIES'], 'Software, Tobacco')

                    r_bad = client.put('/api/config', json={'params': [
                        {'key': 'FUND_FILTER_ENABLED', 'value': 'not_a_bool'},
                    ]})
                    self.assertEqual(r_bad.status_code, 400)

                    r_reload = client.post('/api/config/reload')
                    self.assertEqual(r_reload.status_code, 200)
                # 恢复全局 config 到项目默认 DB
                config_api.cfg.reload()


class CnTxFreshSourceTests(unittest.TestCase):
    def test_parse_tx_fqkline_rows_aligns_volume_units_and_dividend_rows(self):
        from core.cn_data_store import _parse_tx_fqkline_rows

        rows = [
            ['2026-12-08', '12.16', '12.19', '12.35', '12.08', '1408085.0', {'nd': '2026'}],
            ['2026-12-09', '12.16', '12.08', '12.20', '11.93', '1314087'],
        ]
        # 主板/创业板个股：手 → 股（×100）
        df_main = _parse_tx_fqkline_rows(rows, 'sz000001', is_index=False)
        self.assertEqual(len(df_main), 2)
        self.assertAlmostEqual(float(df_main.loc['2026-12-09', 'close']), 12.08)
        self.assertAlmostEqual(float(df_main.loc['2026-12-08', 'volume']), 140808500.0)

        # 科创板个股：本身即为股（×1）
        df_star = _parse_tx_fqkline_rows(rows, 'sh688981', is_index=False)
        self.assertAlmostEqual(float(df_star.loc['2026-12-08', 'volume']), 1408085.0)

        # 指数：统一 ×100 对齐新浪股数口径
        df_idx = _parse_tx_fqkline_rows(rows, 'sh000300', is_index=True)
        self.assertAlmostEqual(float(df_idx.loc['2026-12-08', 'volume']), 140808500.0)

    def test_incremental_download_prefers_tx_recent_and_index_uses_tail_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AStockDataStore(data_dir=tmp)
            # 先种下截止昨日的本地指数与个股
            local_idx = _ohlcv(['2022-01-04', '2026-12-07', '2026-12-08'], 4000.0)
            store._save_local('_idx_HS300', local_idx)

            fresh_idx = _ohlcv(['2026-12-07', '2026-12-08', '2026-12-09'], 4000.0)
            seen_starts: list[str] = []

            def fake_dl_index(index_key, start, retries=2, target_day=None):
                seen_starts.append(start)
                return fresh_idx

            with patch.object(store, '_cap_closed_day', return_value=date(2026, 12, 9)), \
                 patch.object(store, '_download_index', side_effect=fake_dl_index):
                got = store.get_index('HS300', start='2022-01-01', auto_update=True)
                self.assertEqual(got.index[-1].date(), date(2026, 12, 9))
                # 本地已覆盖 2022-01-01 时，增量起始应为 2026-12-03 而非 2022-01-01
                self.assertEqual(seen_starts, ['2026-12-03'])

            # 长历史源滞后 1 日时，自动用 _download_tx_recent 补齐当日收盘 K 线
            sina_raw = pd.DataFrame({
                'date': ['2022-01-04', '2026-12-08'],
                'open': [10.0, 12.16],
                'high': [10.5, 12.35],
                'low': [9.8, 12.08],
                'close': [10.2, 12.19],
                'volume': [1000000.0, 140808500.0],
            })
            tx_tail = _ohlcv(['2026-12-08', '2026-12-09'], 12.19)
            tx_tail.loc['2026-12-08', 'close'] = 12.19
            tx_tail.loc['2026-12-09', 'close'] = 12.08

            with patch('core.cn_data_store.ak.stock_zh_a_daily', return_value=sina_raw), \
                 patch.object(store, '_download_tx_recent', return_value=tx_tail) as mock_tx:
                df = store._download_stock('000001', '2022-01-01', target_day=date(2026, 12, 9))
                self.assertEqual(df.index[-1].date(), date(2026, 12, 9))
                self.assertAlmostEqual(float(df.loc['2026-12-09', 'close']), 12.08)
                mock_tx.assert_called_once()


if __name__ == '__main__':
    unittest.main()
