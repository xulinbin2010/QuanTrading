"""美股（NYSE/Nasdaq）交易日历：整日休市判断。

背景（2026-07-03 事故）：独立日补休当天代码按「周五盘中」下了 MKT/DAY 卖单，
IB 把休市日的 DAY 单顺延到下一交易日（7/6 周一）开盘成交，绕过了当天用户
「保留持仓」的人工决策。任何真实下单前的时段判断必须先过 is_us_trading_day()。

维护说明：
  - 只维护整日休市；提前收盘日（感恩节次日 / 平安夜等 13:00 收盘）不在此列，
    对本系统影响仅限盘中单收不到成交，无顺延风险
  - 日历表覆盖至 _COVERAGE_END；超出范围按普通工作日放行（fail-open）并打
    WARNING 日志提醒补表，避免未来某年系统整体罢工
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from core.logger import get_logger

logger = get_logger('market_calendar')

# NYSE 整日休市日（元旦 / MLK / 总统日 / 耶稣受难日 / 阵亡将士 / 六月节 /
# 独立日 / 劳动节 / 感恩节 / 圣诞，含周末补休规则：周六→前一周五，周日→后一周一）
US_MARKET_HOLIDAYS = {
    # 2025
    date(2025, 1, 1),  date(2025, 1, 20),  date(2025, 2, 17),
    date(2025, 4, 18), date(2025, 5, 26),  date(2025, 6, 19),
    date(2025, 7, 4),  date(2025, 9, 1),   date(2025, 11, 27),
    date(2025, 12, 25),
    # 2026
    date(2026, 1, 1),  date(2026, 1, 19),  date(2026, 2, 16),
    date(2026, 4, 3),  date(2026, 5, 25),  date(2026, 6, 19),
    date(2026, 7, 3),   # 独立日补休（7/4 为周六）← 本次事故触发日
    date(2026, 9, 7),  date(2026, 11, 26), date(2026, 12, 25),
    # 2027
    date(2027, 1, 1),  date(2027, 1, 18),  date(2027, 2, 15),
    date(2027, 3, 26), date(2027, 5, 31),  date(2027, 6, 18),
    date(2027, 7, 5),   # 独立日补休（7/4 为周日）
    date(2027, 9, 6),  date(2027, 11, 25), date(2027, 12, 24),
}

_COVERAGE_END = date(2027, 12, 31)
_warned_out_of_range = False

_ET = ZoneInfo('America/New_York')


def _to_et(now_et: datetime | None = None) -> datetime:
    if now_et is None:
        return datetime.now(_ET)
    if now_et.tzinfo is None:
        return now_et.replace(tzinfo=_ET)
    return now_et.astimezone(_ET)


def et_today(now_et: datetime | None = None) -> date:
    """返回美东（America/New_York）当前日期，自动适配夏令时/冬令时。"""
    return _to_et(now_et).date()


def et_day_utc_bounds(trade_date: date | str) -> tuple[str, str]:
    """将美东交易日 [00:00:00 ET, 次日 00:00:00 ET) 转为 SQLite UTC 时间区间字符串。

    自动按当日是 EDT (UTC-4) 还是 EST (UTC-5) 给出精确边界（如夏令时 04:00:00 UTC、
    冬令时 05:00:00 UTC），供 `created_at >= ? AND created_at < ?` 精确查询。
    """
    d = date.fromisoformat(trade_date) if isinstance(trade_date, str) else trade_date
    start_et = datetime.combine(d, time.min, tzinfo=_ET)
    end_et = datetime.combine(d + timedelta(days=1), time.min, tzinfo=_ET)
    start_utc = start_et.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    end_utc = end_et.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return start_utc, end_utc


def is_us_trading_day(d: date | None = None) -> bool:
    """判断 d（默认＝美东今天）是否为美股交易日。周末与 US_MARKET_HOLIDAYS 为 False。"""
    global _warned_out_of_range
    if d is None:
        d = datetime.now(_ET).date()
    if d.weekday() >= 5:
        return False
    if d > _COVERAGE_END:
        if not _warned_out_of_range:
            logger.warning(f'{d} 超出交易日历维护范围（至 {_COVERAGE_END}），'
                           f'按普通工作日放行 — 请更新 core/market_calendar.py 假日表')
            _warned_out_of_range = True
        return True
    return d not in US_MARKET_HOLIDAYS


def last_closed_us_trading_day(
    now_et: datetime | None = None,
    close_buffer_minutes: int = 15,
) -> date:
    """返回截至 now_et（默认当前美东时间）最近一个「已收盘」的美股交易日。

    只有当美东当天是交易日且已过 16:00 + close_buffer_minutes（默认 16:15 ET）
    才计入当天，否则逐日回退至上一个有效美股交易日（自动跳过周末与 NYSE 假日）。
    """
    now = _to_et(now_et)
    today = now.date()
    if is_us_trading_day(today) and (now.hour, now.minute) >= (16, close_buffer_minutes):
        return today
    d = today - timedelta(days=1)
    while not is_us_trading_day(d):
        d -= timedelta(days=1)
    return d


def count_us_trading_days_between(
    start_exclusive: date | None,
    end_inclusive: date,
) -> int:
    """统计 (start_exclusive, end_inclusive] 区间内包含的美股交易日天数。"""
    if start_exclusive is None or start_exclusive >= end_inclusive:
        return 0
    cnt = 0
    d = start_exclusive + timedelta(days=1)
    while d <= end_inclusive:
        if is_us_trading_day(d):
            cnt += 1
        d += timedelta(days=1)
    return cnt


def get_us_market_status(
    now_et: datetime | None = None,
    close_buffer_minutes: int = 15,
) -> dict:
    """返回当前美股交易时段状态与最近已收盘交易日，供数据新鲜度与 UI 展示。"""
    now = _to_et(now_et)
    d = now.date()
    t = (now.hour, now.minute)
    trading_day = is_us_trading_day(d)
    latest_closed = last_closed_us_trading_day(now, close_buffer_minutes=close_buffer_minutes)

    if d.weekday() >= 5:
        phase, label = 'weekend', '周末休市'
    elif not trading_day:
        phase, label = 'holiday', '美股节假日休市'
    elif t < (9, 30):
        phase, label = 'premarket', '美股盘前'
    elif t < (16, 0):
        phase, label = 'intraday', '美股盘中'
    elif t < (16, close_buffer_minutes):
        phase, label = 'closing', '收盘结算中'
    else:
        phase, label = 'closed', '今日已收盘'

    return {
        'phase': phase,
        'label': label,
        'is_trading_day': trading_day,
        'et_date': d.isoformat(),
        'et_time': now.strftime('%H:%M'),
        'latest_closed_day': latest_closed.isoformat(),
    }
