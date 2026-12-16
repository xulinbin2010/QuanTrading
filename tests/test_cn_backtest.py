"""A 股分板块策略与回测引擎单元测试（全离线合成行情）。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import cn_backtest, cn_market, cn_regime
from web.api.cn import router as cn_router
from web.services import cn_scan_svc, cn_sync_svc


def _make_cn_df(
    closes: list[float],
    volumes: list[float],
    idx: pd.DatetimeIndex,
    opens: list[float] | None = None,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
) -> pd.DataFrame:
    c = np.array(closes, dtype=float)
    o = np.array(opens, dtype=float) if opens is not None else c.copy()
    h = np.array(highs, dtype=float) if highs is not None else np.maximum(o, c) * 1.01
    l = np.array(lows, dtype=float) if lows is not None else np.minimum(o, c) * 0.99
    v = np.array(volumes, dtype=float)
    return pd.DataFrame({'open': o, 'high': h, 'low': l, 'close': c, 'volume': v}, index=idx)


class CNMarketRuleTests(unittest.TestCase):
    def test_board_classification_and_tradable_filters(self):
        self.assertEqual(cn_market.classify_cn_board('600519'), 'main')
        self.assertEqual(cn_market.classify_cn_board('sh600519'), 'main')
        self.assertEqual(cn_market.classify_cn_board('000001.SZ'), 'main')
        self.assertEqual(cn_market.classify_cn_board('002594'), 'main')
        self.assertEqual(cn_market.classify_cn_board('300750'), 'chinext')
        self.assertEqual(cn_market.classify_cn_board('301269'), 'chinext')
        self.assertEqual(cn_market.classify_cn_board('688981'), 'star')

        self.assertIsNone(cn_market.classify_cn_board('830799'))   # 北交所排除
        self.assertIsNone(cn_market.classify_cn_board('920001'))   # 北交所排除
        self.assertIsNone(cn_market.classify_cn_board('_idx_HS300'))
        self.assertIsNone(cn_market.classify_cn_board('^VIX'))

        self.assertTrue(cn_market.is_cn_tradable_code('600519', '贵州茅台'))
        self.assertFalse(cn_market.is_cn_tradable_code('600001', '*ST测试'))
        self.assertFalse(cn_market.is_cn_tradable_code('000002', '＊ＳＴ某股'))
        self.assertFalse(cn_market.is_cn_tradable_code('300001', '某股退'))
        self.assertFalse(cn_market.is_cn_tradable_code('920001', '北交测试'))

    def test_lot_rounding_and_commission(self):
        # 主板 100 股整数倍
        self.assertEqual(cn_market.round_cn_buy_shares('main', 5000.0, 60.0), 0)
        self.assertEqual(cn_market.round_cn_buy_shares('main', 15000.0, 60.0), 200)
        # 科创板 200 股起步，100 股整手（不交易散股）
        self.assertEqual(cn_market.round_cn_buy_shares('star', 5000.0, 30.0), 0)
        self.assertEqual(cn_market.round_cn_buy_shares('star', 10000.0, 30.0), 300)
        # 佣金最低 5 元，卖出含万5印花税
        buy_fee = cn_market.calc_cn_commission(100, 10.0, is_sell=False)
        self.assertAlmostEqual(buy_fee, 5.01, places=2)
        sell_fee = cn_market.calc_cn_commission(1000, 100.0, is_sell=True)
        # 100000 * 0.00025 = 25 + 100000 * 0.0005(50) + 100000 * 0.00001(1) = 76.0
        self.assertAlmostEqual(sell_fee, 76.0, places=2)


class CNBacktestEngineTests(unittest.TestCase):
    def test_board_isolation_limit_up_skip_and_limit_down_defer(self):
        idx = pd.bdate_range('2024-01-02', periods=160)
        bench_c = np.linspace(2000.0, 2250.0, 160)
        bench_df = _make_cn_df(bench_c.tolist(), [1e8] * 160, idx)

        # 300001：第 100 天出买入信号（强突破），但第 101 天开盘一字涨停 (+20%)，必须被跳过
        c1 = np.linspace(20.0, 22.0, 160)
        v1 = np.full(160, 1_000_000.0)
        c1[100] = 24.5
        v1[100] = 3_000_000.0
        o1 = c1.copy()
        h1 = c1 * 1.01
        l1 = c1 * 0.99
        # 第 101 天一字涨停
        lup_px = round(c1[100] * 1.20, 2)
        o1[101] = h1[101] = l1[101] = c1[101] = lup_px

        # 300002：第 100 天同样出买入信号（RS 略低于 300001），第 101 天正常开盘买入；
        # 第 105 天暴跌触发硬止损；第 106 天开盘一字跌停卖不出（顺延），第 107 天打开跌停成功卖出
        c2 = np.linspace(20.0, 22.0, 160)
        v2 = np.full(160, 1_000_000.0)
        c2[100] = 23.8
        v2[100] = 2_800_000.0
        c2[101:105] = 24.0
        c2[105] = 18.0  # 触发 -12% 硬止损
        o2 = c2.copy()
        h2 = c2 * 1.01
        l2 = c2 * 0.99
        # 第 106 天一字跌停
        ldn_px = round(c2[105] * 0.80, 2)
        o2[106] = h2[106] = l2[106] = c2[106] = ldn_px
        # 第 107 天正常开盘
        o2[107] = 14.5
        c2[107] = 14.8
        h2[107] = 15.0
        l2[107] = 14.4

        # 混入跨板块股票 600519 / 688981 / ST 股：chinext 回测必须完全忽略
        c_other = np.linspace(50.0, 90.0, 160)
        v_other = np.full(160, 5_000_000.0)
        v_other[100] = 12_000_000.0

        preloaded = {
            '300001': _make_cn_df(c1.tolist(), v1.tolist(), idx, opens=o1.tolist(), highs=h1.tolist(), lows=l1.tolist()),
            '300002': _make_cn_df(c2.tolist(), v2.tolist(), idx, opens=o2.tolist(), highs=h2.tolist(), lows=l2.tolist()),
            '300003': _make_cn_df(c_other.tolist(), v_other.tolist(), idx),  # ST 股
            '600519': _make_cn_df(c_other.tolist(), v_other.tolist(), idx),  # 主板股
            '688981': _make_cn_df(c_other.tolist(), v_other.tolist(), idx),  # 科创板股
        }
        names = {
            '300001': '一字涨停测试',
            '300002': '跌停顺延测试',
            '300003': '*ST测试',
            '600519': '贵州茅台',
            '688981': '中芯国际',
        }

        res = cn_backtest.run_cn_backtest(
            board='chinext',
            strategy='cn_rs_momentum',
            start=str(idx[70].date()),
            end=str(idx[-1].date()),
            initial_cash=500_000.0,
            preloaded_data=preloaded,
            preloaded_bench=bench_df,
            preloaded_names=names,
        )

        traded_syms = {t['symbol'] for t in res['trades']}
        open_syms = {p['symbol'] for p in res['open_positions']}
        all_syms = traded_syms | open_syms
        self.assertNotIn('600519', all_syms)
        self.assertNotIn('688981', all_syms)
        self.assertNotIn('300003', all_syms)
        # 300002 必须被买入并因跌停顺延后最终卖出（且不可能同日买入同日卖出）
        self.assertIn('300002', traded_syms)
        for t in res['trades']:
            self.assertGreater(t['days_held'], 0)
            self.assertEqual(t['qty'] % 100, 0)
        self.assertGreaterEqual(res['summary']['limit_up_skipped'], 1)
        self.assertGreaterEqual(res['summary']['limit_down_deferred'], 1)

    def test_star_rotation_and_force_flat_in_bear(self):
        idx = pd.bdate_range('2024-01-02', periods=160)
        # 基准先平稳上涨至第 120 天，然后暴跌进入弱市熔断
        bench_c = np.linspace(1000.0, 1200.0, 160)
        bench_c[120:] = np.linspace(1180.0, 880.0, 40)
        bench_df = _make_cn_df(bench_c.tolist(), [1e8] * 160, idx)

        c_star = np.linspace(30.0, 48.0, 160)
        c_star[120:] = np.linspace(47.0, 44.0, 40)
        preloaded = {
            '688001': _make_cn_df(c_star.tolist(), [1_500_000.0] * 160, idx),
            '688002': _make_cn_df((c_star * 0.95).tolist(), [1_200_000.0] * 160, idx),
        }
        names = {'688001': '科创测试甲', '688002': '科创测试乙'}

        res = cn_backtest.run_cn_backtest(
            board='star',
            strategy='cn_rotation',
            start=str(idx[70].date()),
            end=str(idx[-1].date()),
            initial_cash=500_000.0,
            rebalance_days=5,
            rotation_top_n=2,
            force_flat_in_bear=True,
            preloaded_data=preloaded,
            preloaded_bench=bench_df,
            preloaded_names=names,
        )

        self.assertGreater(res['summary']['bear_days'], 0)
        self.assertTrue(len(res['trades']) > 0)
        for t in res['trades']:
            self.assertGreaterEqual(t['qty'], 200)
            self.assertEqual(t['qty'] % 100, 0)
        self.assertTrue(any(t['exit_reason'] == '弱市清仓' for t in res['trades']))

    def test_cn_regime_limits(self):
        self.assertEqual(cn_regime.effective_regime_limits('bull', 6, -0.08), (6, -0.08, True))
        self.assertEqual(cn_regime.effective_regime_limits('neutral', 6, -0.08), (3, -0.06, True))
        self.assertEqual(cn_regime.effective_regime_limits('bear', 6, -0.08)[2], False)

    def test_breadth_override_and_regime_disabled_comparison(self):
        idx = pd.bdate_range('2024-01-02', periods=160)
        # 基准先平稳，第 100 天起慢跌（趋势转空但未触发 -8% 急跌熔断），第 140 天起暴跌触发急跌熔断
        bench_c = np.linspace(3000.0, 3100.0, 160)
        bench_c[90:140] = np.linspace(3080.0, 2940.0, 50)
        bench_c[140:] = np.linspace(2900.0, 2400.0, 20)
        bench_s = pd.Series(bench_c, index=idx)
        breadth_s = pd.Series(0.60, index=idx)

        reg_default = cn_regime.compute_cn_regime_series(bench_s, breadth_s, bear_brake_pct=-0.08, breadth_override_pct=None)
        reg_override = cn_regime.compute_cn_regime_series(bench_s, breadth_s, bear_brake_pct=-0.08, breadth_override_pct=0.55)
        # 在慢跌但宽度 >= 55% 区间（如第 120 天），默认应为 bear，放宽后抬升为 neutral
        self.assertEqual(reg_default.iloc[120]['state'], 'bear')
        self.assertEqual(reg_override.iloc[120]['state'], 'neutral')
        # 一旦急跌熔断（第 155 天），即使宽度 60% 也必须维持 bear
        self.assertTrue(bool(reg_override.iloc[155]['brake']))
        self.assertEqual(reg_override.iloc[155]['state'], 'bear')

        # 验证 regime_enabled=False 时弱市也不强制清仓且继续交易
        bench_df = _make_cn_df(bench_c.tolist(), [1e8] * 160, idx)
        c_star = np.linspace(30.0, 48.0, 160)
        preloaded = {
            '688001': _make_cn_df(c_star.tolist(), [1_500_000.0] * 160, idx),
            '688002': _make_cn_df((c_star * 0.96).tolist(), [1_200_000.0] * 160, idx),
        }
        names = {'688001': '科创甲', '688002': '科创乙'}
        res_off = cn_backtest.run_cn_backtest(
            board='star',
            strategy='cn_rotation',
            start=str(idx[70].date()),
            end=str(idx[-1].date()),
            initial_cash=500_000.0,
            rebalance_days=5,
            rotation_top_n=2,
            regime_enabled=False,
            force_flat_in_bear=True,
            preloaded_data=preloaded,
            preloaded_bench=bench_df,
            preloaded_names=names,
        )
        self.assertFalse(res_off['params']['regime_enabled'])
        self.assertFalse(any(t['exit_reason'] == '弱市清仓' for t in res_off['trades']))
        self.assertGreater(len(res_off['open_positions']) + len(res_off['trades']), 0)
        for t in res_off['trades']:
            self.assertGreaterEqual(t['qty'], 200)
            self.assertEqual(t['qty'] % 100, 0)
        for p in res_off['open_positions']:
            self.assertGreaterEqual(p['qty'], 200)
            self.assertEqual(p['qty'] % 100, 0)

    def test_cn_n_wave_backtest_integration_and_default_12d_time_stop(self):
        idx = pd.bdate_range('2024-01-02', periods=130)
        bench_c = np.linspace(3200.0, 3500.0, 130)
        bench_df = _make_cn_df(bench_c.tolist(), [1e8] * 130, idx)

        c = np.linspace(15.0, 17.0, 130)
        o = c * 0.996
        h = c * 1.01
        l = c * 0.99
        v = np.full(130, 1_000_000.0)
        # 第 85 天首板，86~88 缩量回踩，89 放量反包触发 T+1(第90天)买入，之后横盘满 12 个交易日触发紧凑时间止损
        c[84] = 16.0
        o[85], l[85], c[85], h[85], v[85] = 16.08, 16.02, 17.60, 17.60, 2_600_000.0
        o[86:89] = [17.40, 17.10, 16.95]
        c[86:89] = [17.15, 16.90, 17.05]
        h[86:89] = [17.50, 17.20, 17.15]
        l[86:89] = [17.00, 16.80, 16.85]
        v[86:89] = [1_300_000.0, 1_000_000.0, 900_000.0]
        o[89], l[89], c[89], h[89], v[89] = 17.10, 17.05, 17.75, 17.85, 1_500_000.0
        # 第 90 天起横盘在 17.80（未达 +3% 门槛），验证 12 交易日时间止损卖出
        o[90:] = 17.80
        c[90:] = 17.80
        h[90:] = 17.90
        l[90:] = 17.70

        preloaded = {
            '600888': _make_cn_df(c.tolist(), v.tolist(), idx, opens=o.tolist(), highs=h.tolist(), lows=l.tolist()),
        }
        res = cn_backtest.run_cn_backtest(
            board='main',
            strategy='cn_n_wave',
            bear_mode='guarded_bear',
            start=str(idx[70].date()),
            end=str(idx[-1].date()),
            initial_cash=500_000.0,
            preloaded_data=preloaded,
            preloaded_bench=bench_df,
            preloaded_names={'600888': 'N字测试股'},
        )
        self.assertEqual(res['params']['strategy'], 'cn_n_wave')
        self.assertEqual(res['params']['time_stop_days'], 12)
        self.assertEqual(res['params']['bear_mode'], 'guarded_bear')
        self.assertTrue(any(t['symbol'] == '600888' and t['exit_reason'] == '时间止损' for t in res['trades']))


class CNWebApiTests(unittest.TestCase):
    def test_cn_api_endpoints(self):
        app = FastAPI()
        app.include_router(cn_router)
        client = TestClient(app)

        r_boards = client.get('/api/cn/boards')
        self.assertEqual(r_boards.status_code, 200)
        keys = [b['key'] for b in r_boards.json()['boards']]
        self.assertEqual(keys, ['main', 'chinext', 'star'])

        with patch.object(cn_sync_svc, 'get_cn_freshness', return_value={'board': 'main', 'status': 'up_to_date', 'needs_sync': False}):
            r_fresh = client.get('/api/cn/freshness?board=main')
            self.assertEqual(r_fresh.status_code, 200)
            self.assertEqual(r_fresh.json()['board'], 'main')

        with patch.object(cn_scan_svc, 'scan_cn_board', return_value={'board': 'chinext', 'rows': [], 'buy_count': 0}):
            r_scan = client.get('/api/cn/scan?board=chinext')
            self.assertEqual(r_scan.status_code, 200)
            self.assertEqual(r_scan.json()['board'], 'chinext')

        with patch.object(cn_scan_svc, 'get_cn_stock_detail', return_value={'symbol': '600519', 'ohlcv': [], 'factors': []}):
            r_stk = client.get('/api/cn/stock/600519')
            self.assertEqual(r_stk.status_code, 200)
            self.assertEqual(r_stk.json()['symbol'], '600519')

        r_bad_board = client.post('/api/cn/backtest/run', json={'board': 'bse', 'strategy': 'cn_rs_momentum'})
        self.assertEqual(r_bad_board.status_code, 400)

        r_bad_breadth = client.post('/api/cn/backtest/run', json={
            'board': 'main',
            'strategy': 'cn_rs_momentum',
            'breadth_override_pct': 1.2,
        })
        self.assertEqual(r_bad_breadth.status_code, 400)


if __name__ == '__main__':
    unittest.main()
