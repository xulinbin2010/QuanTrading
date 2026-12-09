"""A 股板块制度、代码校验、涨跌停、手数与税费工具模块。

三板块严格拆池独立运行（互不混合）：
  - main（沪深主板）：600/601/603/605/000/001/002/003，基准 HS300，±10%，100 股整手
  - chinext（创业板）：300/301，基准 CYB，±20%，100 股整手
  - star（科创板）：688，基准 KC50，±20%，200 股起步、100 股整数倍（不交易散股）
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

_CN_TZ = ZoneInfo('Asia/Shanghai')

CN_BOARDS: dict[str, dict] = {
    'main': {
        'key': 'main',
        'name': '沪深主板',
        'short_name': '主板',
        'prefixes': ('600', '601', '603', '605', '000', '001', '002', '003'),
        'benchmark': 'HS300',
        'benchmark_code': '000300',
        'benchmark_name': '沪深300',
        'limit_pct': 0.10,
        'min_buy_shares': 100,
        'buy_step': 100,
        'description': '沪深主板（±10% 涨跌停 · 100 股整手 · 沪深300 基准）',
        'defaults': {
            'rs_period': 63,
            'stop_loss_pct': -0.08,
            'atr_stop_multiplier': 2.2,
            'atr_stop_floor': -0.12,
            'trail_activate_pct': 0.12,
            'trail_stop_pct': -0.06,
            'avoid_limit_up_pct': 0.095,
            'max_positions': 6,
            'position_pct': 0.15,
            'rebalance_days': 10,
            'rotation_top_n': 5,
            'bear_brake_pct': -0.08,
        },
    },
    'chinext': {
        'key': 'chinext',
        'name': '创业板',
        'short_name': '创业板',
        'prefixes': ('300', '301'),
        'benchmark': 'CYB',
        'benchmark_code': '399006',
        'benchmark_name': '创业板指',
        'limit_pct': 0.20,
        'min_buy_shares': 100,
        'buy_step': 100,
        'description': '创业板（300/301 · ±20% 涨跌停 · 100 股整手 · 创业板指基准）',
        'defaults': {
            'rs_period': 40,
            'stop_loss_pct': -0.12,
            'atr_stop_multiplier': 2.8,
            'atr_stop_floor': -0.16,
            'trail_activate_pct': 0.18,
            'trail_stop_pct': -0.08,
            'avoid_limit_up_pct': 0.19,
            'max_positions': 5,
            'position_pct': 0.18,
            'rebalance_days': 5,
            'rotation_top_n': 5,
            'bear_brake_pct': -0.10,
        },
    },
    'star': {
        'key': 'star',
        'name': '科创板',
        'short_name': '科创板',
        'prefixes': ('688',),
        'benchmark': 'KC50',
        'benchmark_code': '000688',
        'benchmark_name': '科创50',
        'limit_pct': 0.20,
        'min_buy_shares': 200,
        'buy_step': 100,
        'description': '科创板（688 · ±20% 涨跌停 · 200 股起/100 股整手 · 科创50基准）',
        'defaults': {
            'rs_period': 40,
            'stop_loss_pct': -0.13,
            'atr_stop_multiplier': 3.0,
            'atr_stop_floor': -0.18,
            'trail_activate_pct': 0.20,
            'trail_stop_pct': -0.09,
            'avoid_limit_up_pct': 0.19,
            'max_positions': 5,
            'position_pct': 0.18,
            'rebalance_days': 5,
            'rotation_top_n': 5,
            'bear_brake_pct': -0.10,
        },
    },
}

VALID_CN_BOARDS: tuple[str, ...] = ('main', 'chinext', 'star')


def get_board_config(board: str) -> dict:
    """返回指定板块配置，无效板块抛出 ValueError。"""
    key = str(board or '').strip().lower()
    if key not in CN_BOARDS:
        raise ValueError(f'未知 A 股板块: {board}，可选：{", ".join(VALID_CN_BOARDS)}')
    return CN_BOARDS[key]


def normalize_cn_code(code: str | None) -> str:
    """规范化 A 股代码：去掉 sh/sz/bj 前缀或 .SH/.SZ 后缀；指数/非法符号保留识别特征。"""
    if code is None:
        return ''
    s = str(code).strip().upper()
    if not s:
        return ''
    if s.startswith('_IDX_') or s.startswith('^') or 'VIX' in s:
        return s
    s = re.sub(r'\.(SH|SZ|BJ)$', '', s)
    s = re.sub(r'^(SH|SZ|BJ)', '', s)
    if s.isdigit() and len(s) <= 6:
        return s.zfill(6)
    return s


def classify_cn_board(code: str | None) -> str | None:
    """识别 6 位 A 股代码所属板块：'main' / 'chinext' / 'star'，其余返回 None。"""
    norm = normalize_cn_code(code)
    if not re.fullmatch(r'\d{6}', norm):
        return None
    for board_key, cfg in CN_BOARDS.items():
        if norm.startswith(cfg['prefixes']):
            return board_key
    return None


def is_st_or_delisting(name: str | None) -> bool:
    """判断是否 ST / *ST / 退市风险警示股票。"""
    if not name:
        return False
    norm = unicodedata.normalize('NFKC', str(name)).upper().replace(' ', '')
    return 'ST' in norm or '退' in norm


def is_cn_tradable_code(code: str | None, name: str | None = None) -> bool:
    """判断是否为可交易 A 股（属于主板/创业板/科创板，排除北交所、指数、ST/*ST）。"""
    if classify_cn_board(code) is None:
        return False
    if is_st_or_delisting(name):
        return False
    return True


def limit_pct_for_board(board: str) -> float:
    return float(get_board_config(board)['limit_pct'])


def is_limit_up_blocked(
    open_p: float,
    high_p: float,
    low_p: float,
    prev_close: float,
    limit_pct: float,
    tol: float = 0.003,
) -> bool:
    """判定开盘是否一字涨停封板（无法买进）。"""
    if prev_close <= 0 or open_p <= 0:
        return False
    up_line = prev_close * (1.0 + limit_pct - tol)
    return open_p >= up_line and low_p >= open_p * (1.0 - 0.002)


def is_limit_down_blocked(
    open_p: float,
    high_p: float,
    low_p: float,
    prev_close: float,
    limit_pct: float,
    tol: float = 0.003,
) -> bool:
    """判定开盘是否一字跌停封板（无法卖出）。"""
    if prev_close <= 0 or open_p <= 0:
        return False
    down_line = prev_close * (1.0 - limit_pct + tol)
    return open_p <= down_line and high_p <= open_p * (1.0 + 0.002)


def round_cn_buy_shares(board: str, budget: float, price: float) -> int:
    """按板块最小交易单位向下取整可买股数（全板块统一 100 股整数倍，不交易散股）。

    - 主板 / 创业板：100 股起步，100 股整数倍
    - 科创板：200 股起步，100 股整数倍
    """
    if budget <= 0 or price <= 0:
        return 0
    cfg = get_board_config(board)
    min_shares = int(cfg['min_buy_shares'])
    step = int(cfg['buy_step'])
    raw = int(budget // price)
    if raw < min_shares:
        return 0
    if step <= 1:
        return raw
    return (raw // step) * step


def calc_cn_commission(
    shares: int,
    price: float,
    is_sell: bool = False,
    comm_rate: float = 0.00025,
    min_comm: float = 5.0,
    stamp_tax: float = 0.0005,
    transfer_rate: float = 0.00001,
) -> float:
    """A 股交易税费：双向佣金（最低 5 元）+ 过户费 + 卖出印花税（默认万 5）。"""
    if shares <= 0 or price <= 0:
        return 0.0
    amount = shares * price
    comm = max(min_comm, amount * comm_rate)
    transfer = amount * transfer_rate
    tax = amount * stamp_tax if is_sell else 0.0
    return round(comm + transfer + tax, 2)


def latest_cn_closed_trading_day(now: datetime | None = None) -> date:
    """返回最近一个已收盘的 A 股工作日（按北京时间 15:05 收盘划界，跳过周末）。"""
    dt = now.astimezone(_CN_TZ) if now else datetime.now(_CN_TZ)
    d = dt.date()
    if d.weekday() < 5 and dt.time() >= dtime(15, 5):
        return d
    cur = d - timedelta(days=1) if d.weekday() < 5 else d
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


def cn_market_status(now: datetime | None = None) -> dict:
    """返回当前 A 股市场时段状态（北京时间）。"""
    dt = now.astimezone(_CN_TZ) if now else datetime.now(_CN_TZ)
    wd = dt.weekday()
    t = dt.time()
    closed_day = latest_cn_closed_trading_day(dt)
    if wd >= 5:
        phase, label = 'weekend', '周末休市'
    elif t < dtime(9, 30):
        phase, label = 'pre_market', '盘前'
    elif dtime(9, 30) <= t <= dtime(11, 30):
        phase, label = 'morning', '早盘交易中'
    elif dtime(11, 30) < t < dtime(13, 0):
        phase, label = 'noon_break', '午间休市'
    elif dtime(13, 0) <= t < dtime(15, 5):
        phase, label = 'afternoon', '午盘交易中'
    else:
        phase, label = 'closed', '今日已收盘'
    return {
        'phase': phase,
        'label': label,
        'is_trading_day': wd < 5,
        'cn_date': dt.date().isoformat(),
        'cn_time': dt.strftime('%H:%M'),
        'latest_closed_day': closed_day.isoformat(),
    }
