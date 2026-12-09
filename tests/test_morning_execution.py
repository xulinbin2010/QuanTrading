"""早盘企稳窗口自动交易、BMO/AMC 财报过滤、夏/冬令时与超时撤单专项测试。"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

import auto_trader
import config
import confirm_fills
from core import earnings
from core.database import Database
from core.market_calendar import et_day_utc_bounds
from core.pool_policy import PoolPolicy
from web.services import scheduler_svc


# ════════════════════════════════════════════════════════════════
# 1. 夏令时 / 冬令时与跨零点订单 UTC 区间测试
# ════════════════════════════════════════════════════════════════

def test_et_day_utc_bounds_dst_and_std():
    # 夏令时 EDT (UTC-4)：00:00 ET = 04:00 UTC
    assert et_day_utc_bounds('2026-07-08') == (
        '2026-07-08 04:00:00',
        '2026-07-09 04:00:00',
    )
    # 冬令时 EST (UTC-5)：00:00 ET = 05:00 UTC
    assert et_day_utc_bounds('2026-12-08') == (
        '2026-12-08 05:00:00',
        '2026-12-09 05:00:00',
    )


def test_get_pending_orders_uses_et_day_utc_bounds():
    """跨 UTC 零点的美东盘后订单归属当日；美东前一日深夜订单不误归当日。"""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'test_tz.db'
        with patch.object(config, 'DB_PATH', str(db_path)):
            db = Database()
            db.connect()
            try:
                rows = [
                    # 前一日美东 23:30 EST = UTC 2026-12-08 04:30:00（不应算入 12-08）
                    ('PREV', 'BUY', 'LMT', 10, 100.0, None, 'Submitted', 101, '2026-12-08 04:30:00'),
                    # 当日美东 10:15 EST = UTC 2026-12-08 15:15:00（应命中 12-08）
                    ('OPEN_BUY', 'BUY', 'LMT', 10, 100.0, None, 'Submitted', 102, '2026-12-08 15:15:00'),
                    # 当日美东 19:30 EST = UTC 2026-12-09 00:30:00（跨 UTC 零点，仍应命中 12-08）
                    ('LATE_BUY', 'BUY', 'LMT', 10, 100.0, None, 'Submitted', 103, '2026-12-09 00:30:00'),
                ]
                db.cursor.executemany(
                    """
                    INSERT INTO orders
                        (symbol, action, order_type, quantity, price, filled_price, status, order_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                db.conn.commit()

                pending = db.get_pending_orders('2026-12-08')
                syms = [r[1] for r in pending]
                assert syms == ['OPEN_BUY', 'LATE_BUY']
            finally:
                db.close()


def test_cron_trigger_auto_shifts_between_edt_and_est():
    """美东 10:15 在夏令时对应北京 22:15，在冬令时对应北京 23:15。"""
    trigger = CronTrigger(minute='15', hour='10', day_of_week='mon-fri', timezone='America/New_York')
    cst = ZoneInfo('Asia/Shanghai')

    # 夏令时：2026-07-08 周三
    summer_ref = datetime(2026, 7, 8, 12, 0, tzinfo=timezone.utc)
    summer_fire = trigger.get_next_fire_time(None, summer_ref).astimezone(cst)
    assert (summer_fire.hour, summer_fire.minute) == (22, 15)

    # 冬令时：2026-12-08 周二
    winter_ref = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    winter_fire = trigger.get_next_fire_time(None, winter_ref).astimezone(cst)
    assert (winter_fire.hour, winter_fire.minute) == (23, 15)


# ════════════════════════════════════════════════════════════════
# 2. BMO / AMC 财报窗口与持仓标注测试
# ════════════════════════════════════════════════════════════════

def test_earnings_block_bmo_amc_and_weekend():
    today_fri = date(2026, 12, 4)  # 周五
    today_tue = date(2026, 12, 8)  # 周二

    # 跨周末：周五遇到下周一 BMO（仅隔 1 个交易日）→ 拦截
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': date(2026, 12, 7), 'timing': 'BMO'}
    ]):
        blocked, reason = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_fri)
        assert blocked is True
        assert '1 个交易日' in reason

    # 今日 AMC → 前瞻拦截
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': today_tue, 'timing': 'AMC'}
    ]):
        blocked, reason = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_tue)
        assert blocked is True
        assert 'AMC' in reason

    # 今日 BMO → 刚发财报冷却拦截
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': today_tue, 'timing': 'BMO'}
    ]):
        blocked, reason = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_tue)
        assert blocked is True
        assert 'BMO' in reason and '冷却' in reason

    # 昨夜 AMC（周一 12-07 盘后）→ 周二首日消化冷却拦截
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': date(2026, 12, 7), 'timing': 'AMC'}
    ]):
        blocked, reason = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_tue)
        assert blocked is True
        assert 'AMC' in reason and '冷却' in reason

    # 昨日 BMO（周一盘前已发，周二是第 2 个交易日）→ post_cooldown_days=1 时放行
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': date(2026, 12, 7), 'timing': 'BMO'}
    ]):
        blocked, _ = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_tue)
        assert blocked is False

    # 2 个交易日前 AMC（上周五 12-04 盘后）→ post_cooldown_days=1 时周二已过冷却期，放行
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': date(2026, 12, 4), 'timing': 'AMC'}
    ]):
        blocked, _ = earnings.check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1, today_et=today_tue)
        assert blocked is False


def test_holding_earnings_badge_and_legacy_compat():
    today_tue = date(2026, 12, 8)
    with patch.object(earnings, 'get_earnings_events', return_value=[
        {'date': date(2026, 12, 10), 'timing': 'AMC'}
    ]):
        badge = earnings.format_holding_earnings_badge('AVGO', warn_days=5, today_et=today_tue)
        assert '距今 2 交易日' in badge and 'AMC' in badge

    # 兼容旧接口 prefetch_earnings 返回 dict[str, date | None]
    with patch.object(earnings, 'prefetch_earnings_detail', return_value={
        'AVGO': [{'date': date(2026, 12, 10), 'timing': 'AMC'}],
        'NONE': [],
    }), patch.object(earnings, 'et_today', return_value=today_tue):
        res = earnings.prefetch_earnings(['AVGO', 'NONE'])
        assert res == {'AVGO': date(2026, 12, 10), 'NONE': None}


# ════════════════════════════════════════════════════════════════
# 3. auto_trader 早盘双向护栏、限价单与 --refresh-exits 测试
# ════════════════════════════════════════════════════════════════

class _DummyIB:
    def __init__(self, positions=None):
        self._positions = positions or []

    def positions(self):
        return list(self._positions)

    def openTrades(self):
        return []

    def cancelOrder(self, order):
        pass

    def sleep(self, _sec):
        pass


class _DummyAccount:
    def __init__(self, ib, db=None):
        self.net_liq = 100_000.0
        self.cash = 100_000.0

    def _get_value(self, key: str) -> float:
        return self.net_liq if key == 'NetLiquidation' else self.cash

    def print_balance(self):
        pass

    def print_positions(self):
        pass


class _DummyTrader:
    def __init__(self, ib, db=None):
        self.limit_buys = []
        self.market_buys = []
        self.limit_sells = []
        self.market_sells = []

    def limit_buy(self, symbol, qty, price, tif='DAY'):
        self.limit_buys.append((symbol, qty, price, tif))
        return SimpleNamespace(orderStatus=SimpleNamespace(status='Submitted'))

    def market_buy(self, symbol, qty, tif='DAY'):
        self.market_buys.append((symbol, qty, tif))
        return SimpleNamespace(orderStatus=SimpleNamespace(status='Submitted'))

    def limit_sell(self, symbol, qty, price, tif='DAY'):
        self.limit_sells.append((symbol, qty, price, tif))
        return SimpleNamespace(orderStatus=SimpleNamespace(status='Submitted'))

    def market_sell(self, symbol, qty, tif='DAY'):
        self.market_sells.append((symbol, qty, tif))
        return SimpleNamespace(orderStatus=SimpleNamespace(status='Submitted'))


def test_intraday_bidirectional_guard_and_limit_buy():
    """早盘 DAY 买入：涨超+3%/跌超-3%/无现价均跳过且不占槽，合格标的按现价重算股数并下 DAY LMT。"""
    trader_holder = {}

    def _make_trader(ib, db=None):
        t = _DummyTrader(ib, db=db)
        trader_holder['t'] = t
        return t

    signals = {
        'buy': [
            # 涨 +4.5% → 拦截
            {'symbol': 'HOT', 'rs_score': 0.5, 'close': 100.0, 'vol_ratio': 2.0, 'sector': 'Tech', 'pool': 'index_base', 'rank_tier': 0},
            # 跌 -4.2% → 拦截
            {'symbol': 'DROP', 'rs_score': 0.45, 'close': 100.0, 'vol_ratio': 2.0, 'sector': 'Tech', 'pool': 'index_base', 'rank_tier': 0},
            # 取不到现价 → 拦截
            {'symbol': 'NOPX', 'rs_score': 0.44, 'close': 100.0, 'vol_ratio': 2.0, 'sector': 'Tech', 'pool': 'index_base', 'rank_tier': 0},
            # 涨 +1.2% → 放行，限价 = round(101.2 * 1.004, 2) = 101.60
            {'symbol': 'OK1', 'rs_score': 0.40, 'close': 100.0, 'vol_ratio': 2.0, 'sector': 'Tech', 'pool': 'index_base', 'rank_tier': 0},
            # 涨 +2.8% → 放行，102.8 * 1.004 = 103.21 超过 +3% 天花板 103.00，封顶 103.00
            {'symbol': 'OK2', 'rs_score': 0.35, 'close': 100.0, 'vol_ratio': 2.0, 'sector': 'Healthcare', 'pool': 'index_base', 'rank_tier': 0},
        ],
        'sell': [],
        '_prices': {},
        '_atr': {},
        '_mss': 0.2,
    }

    live_map = {
        'HOT': (104.5, 'IB-1m'),
        'DROP': (95.8, 'IB-1m'),
        'NOPX': (None, 'unavailable'),
        'OK1': (101.2, 'IB-1m'),
        'OK2': (102.8, 'yfinance'),
    }

    fake_db = MagicMock()
    fake_db.get_pending_orders.return_value = []
    ib = _DummyIB()

    with patch.object(auto_trader, 'Account', _DummyAccount), \
         patch.object(auto_trader, 'Trading', _make_trader), \
         patch.object(auto_trader, 'get_order_tif', return_value='DAY'), \
         patch.object(auto_trader, '_fetch_live_price', side_effect=lambda _ib, sym: live_map[sym]), \
         patch.object(auto_trader, 'check_earnings_block', return_value=(False, '')), \
         patch.object(auto_trader, 'build_pool_policies', return_value=[
             PoolPolicy(
                 name='index_base',
                 members=None,
                 signal_params={},
                 rank_tier=0,
                 max_positions=None,
                 sector_cap_exempt=False,
             ),
         ]), \
         patch.object(auto_trader, 'MAX_POSITIONS', 2), \
         patch.object(auto_trader, 'POSITION_PCT', 0.15), \
         patch.object(auto_trader, 'CASH_RESERVE_PCT', 0.10), \
         patch.object(config, 'MAX_POSITIONS', 2), \
         patch.object(config, 'MSS_BULL_MAX_POS', 2), \
         patch.object(config, 'MSS_BEAR_MAX_POS', 2), \
         patch.object(config, 'POSITION_PCT', 0.15), \
         patch.object(config, 'INTRADAY_MAX_GAP_UP', 0.03), \
         patch.object(config, 'INTRADAY_MAX_GAP_DOWN', -0.03), \
         patch.object(config, 'INTRADAY_LIMIT_BUFFER', 0.004):
        auto_trader._execute_inner(signals, dry_run=False, db=fake_db, conn=None, ib=ib, entries_only=True)

    t = trader_holder['t']
    assert t.market_buys == [], '盘中买入绝不允许走裸市价单'
    assert len(t.limit_buys) == 2
    # OK1: 100,000 * 0.15 = 15,000 / 101.2 = 148 股, 限价 101.60
    assert t.limit_buys[0] == ('OK1', 148, 101.6, 'DAY')
    # OK2: 15,000 / 102.8 = 145 股, 限价被 +3% 天花板封顶在 103.00
    assert t.limit_buys[1] == ('OK2', 145, 103.0, 'DAY')


def test_dry_run_refresh_exits_writes_pending_only_no_orders():
    """--dry-run --refresh-exits 刷新 pending_exits（附财报标注），但不提交任何买卖单（含灾难止损）。"""
    trader_holder = {}

    def _make_trader(ib, db=None):
        t = _DummyTrader(ib, db=db)
        trader_holder['t'] = t
        return t

    pos_hard = SimpleNamespace(contract=SimpleNamespace(symbol='MU', secType='STK'), position=100, avgCost=100.0)
    pos_dis = SimpleNamespace(contract=SimpleNamespace(symbol='SMCI', secType='STK'), position=50, avgCost=100.0)
    ib = _DummyIB(positions=[pos_hard, pos_dis])

    signals = {
        'buy': [{'symbol': 'NVDA', 'rs_score': 0.5, 'close': 120.0, 'vol_ratio': 2.0, 'sector': 'Tech', 'pool': 'index_base', 'rank_tier': 0}],
        'sell': [],
        '_prices': {'MU': 84.0, 'SMCI': 72.0},  # MU -16% 待确认; SMCI -28% 灾难止损
        '_atr': {},
        '_mss': 0.2,
    }

    fake_db = MagicMock()
    fake_db.get_pending_orders.return_value = []
    fake_db.upsert_pending_exit.return_value = (1, True)
    fake_db.expire_stale_pending_exits.return_value = 0

    with patch.object(auto_trader, 'Account', _DummyAccount), \
         patch.object(auto_trader, 'Trading', _make_trader), \
         patch.object(auto_trader, 'get_order_tif', return_value='OPG'), \
         patch.object(auto_trader, 'prefetch_earnings_detail', return_value={}), \
         patch.object(auto_trader, 'format_holding_earnings_badge', side_effect=lambda sym, **kw: '⚠️ 财报: 明日 12-09 AMC' if sym == 'MU' else ''), \
         patch.object(auto_trader, 'check_earnings_block', return_value=(False, '')), \
         patch.object(auto_trader, 'get_stock_info', return_value={}), \
         patch.object(auto_trader, 'build_pool_policies', return_value=[
             PoolPolicy(
                 name='index_base',
                 members=None,
                 signal_params={},
                 rank_tier=0,
                 max_positions=None,
                 sector_cap_exempt=False,
             ),
         ]), \
         patch('core.data_store.DataStore.get', return_value={}):
        auto_trader._execute_inner(signals, dry_run=True, db=fake_db, conn=None, ib=ib, refresh_exits=True)

    t = trader_holder['t']
    assert t.limit_buys == [] and t.market_buys == []
    assert t.limit_sells == [] and t.market_sells == [], '预览模式灾难止损也绝不下单'
    fake_db.record_auto_exit.assert_not_called()
    fake_db.upsert_pending_exit.assert_called_once()
    call_args = fake_db.upsert_pending_exit.call_args.args
    assert call_args[0] == 'MU'
    assert '⚠️ 财报: 明日 12-09 AMC' in call_args[6]


# ════════════════════════════════════════════════════════════════
# 4. confirm_fills 超时撤单与防误追单测试
# ════════════════════════════════════════════════════════════════

def _make_trade(order_id: int, symbol: str, action: str, tif: str, status: str, filled: float = 0.0, avg: float = 0.0):
    order = SimpleNamespace(orderId=order_id, action=action, tif=tif)
    return SimpleNamespace(
        contract=SimpleNamespace(symbol=symbol),
        order=order,
        orderStatus=SimpleNamespace(status=status, filled=filled, avgFillPrice=avg),
    )


def test_confirm_fills_cancels_only_unfilled_today_buy_lmt():
    """--cancel-unfilled-buys 仅撤当日未成交 BUY LMT，不撤 SELL 单、不撤手工单、且 DAY LMT 不触发 _try_rebuy。"""
    today_et = confirm_fills.et_today().strftime('%Y-%m-%d')

    fake_ib = MagicMock()
    fake_ib.positions.return_value = []
    fake_conn = MagicMock()
    fake_conn.connect.return_value = fake_ib

    fake_db = MagicMock()
    fake_db.expire_stale_orders.return_value = 0
    # DB 只登记 201(未成交 BUY LMT)、202(未成交 SELL MKT)、203(已撤 DAY BUY LMT)、204(已撤 OPG BUY LMT)
    fake_db.get_pending_orders.return_value = [
        (1, 'NVDA', 'BUY',  'LMT', 50, 130.0, 201),
        (2, 'AMD',  'SELL', 'MKT', 40, None,  202),
        (3, 'AVGO', 'BUY',  'LMT', 20, 200.0, 203),
        (4, 'TSM',  'BUY',  'LMT', 30, 190.0, 204),
    ]

    t_201 = _make_trade(201, 'NVDA', 'BUY',  'DAY', 'Submitted')
    t_202 = _make_trade(202, 'AMD',  'SELL', 'DAY', 'Submitted')
    t_203 = _make_trade(203, 'AVGO', 'BUY',  'DAY', 'Cancelled')
    t_204 = _make_trade(204, 'TSM',  'BUY',  'OPG', 'Cancelled')
    t_manual = _make_trade(999, 'AAPL', 'BUY', 'DAY', 'Submitted')  # 不在 DB 登记的手工单

    trade_map = {201: t_201, 202: t_202, 203: t_203, 204: t_204, 999: t_manual}

    with patch.object(confirm_fills, 'Database', return_value=fake_db), \
         patch.object(confirm_fills, 'IBConnection', return_value=fake_conn), \
         patch.object(confirm_fills, '_fetch_ib_data', return_value=({}, trade_map)), \
         patch.object(confirm_fills, '_try_rebuy') as mock_rebuy, \
         patch.object(confirm_fills, '_run_same_day_replenish'):
        confirm_fills.run(today_et, cancel_unfilled_buys=True)

    # 只有 201 被自动撤单，202(SELL) 和 999(手工单) 均未被撤
    cancelled_ids = [c.args[0].orderId for c in fake_ib.cancelOrder.call_args_list]
    assert cancelled_ids == [201]
    # 只有 OPG 的 204 触发 _try_rebuy，DAY 的 201/203 均不追单
    rebuy_syms = [c.args[3] for c in mock_rebuy.call_args_list]
    assert rebuy_syms == ['TSM']


def test_confirm_fills_never_cancels_for_historical_date():
    fake_ib = MagicMock()
    fake_ib.positions.return_value = []
    fake_conn = MagicMock()
    fake_conn.connect.return_value = fake_ib

    fake_db = MagicMock()
    fake_db.expire_stale_orders.return_value = 0
    fake_db.get_pending_orders.return_value = [
        (1, 'NVDA', 'BUY', 'LMT', 50, 130.0, 301),
    ]
    t_301 = _make_trade(301, 'NVDA', 'BUY', 'DAY', 'Submitted')

    with patch.object(confirm_fills, 'Database', return_value=fake_db), \
         patch.object(confirm_fills, 'IBConnection', return_value=fake_conn), \
         patch.object(confirm_fills, '_fetch_ib_data', return_value=({}, {301: t_301})), \
         patch.object(confirm_fills, '_run_same_day_replenish'):
        confirm_fills.run('2025-01-02', cancel_unfilled_buys=True)

    fake_ib.cancelOrder.assert_not_called()


# ════════════════════════════════════════════════════════════════
# 5. 调度器四段式任务注册与零 ib_insync 依赖验证
# ════════════════════════════════════════════════════════════════

def test_scheduler_registers_four_ny_ib_tasks_disabled_by_default():
    expected = {
        'ib_premarket_preview': ('45 8 * * 1-5', '--dry-run --refresh-exits'),
        'ib_morning_exits':     ('5 10 * * 1-5', '--run --exits-only'),
        'ib_morning_entries':   ('15 10 * * 1-5', '--run --entries-only'),
        'ib_confirm_fills':     ('45 10 * * 1-5', '--cancel-unfilled-buys'),
    }
    by_id = {t['task_id']: t for t in scheduler_svc.DEFAULT_TASKS}
    for tid, (cron, cmd_frag) in expected.items():
        assert tid in by_id, f'缺少任务 {tid}'
        assert tid in scheduler_svc.NY_TASKS, f'{tid} 必须在 NY_TASKS（美东时区）'
        assert tid not in scheduler_svc.DEPRECATED_TASK_IDS
        assert by_id[tid]['cron_expr'] == cron
        assert cmd_frag in by_id[tid]['command']
        assert by_id[tid]['enabled'] is False


def test_scheduler_import_has_zero_ib_insync_dependency():
    """确认导入 web.services.scheduler_svc 不会加载 ib_insync。"""
    proc = subprocess.run(
        [
            sys.executable,
            '-c',
            'import sys, web.services.scheduler_svc; assert "ib_insync" not in sys.modules',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
