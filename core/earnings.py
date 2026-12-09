"""
财报日历回避与持仓提示模块（支持 BMO 盘前 / AMC 盘后精准识别）

用法：
  # 新接口（推荐，支持交易日口径 + BMO/AMC 识别 + 刚发财报冷却）：
  from core.earnings import (
      prefetch_earnings_detail,
      check_earnings_block,
      format_holding_earnings_badge,
  )
  blocked, reason = check_earnings_block('NVDA', avoid_days=2, post_cooldown_days=1)

  # 兼容旧接口（Web 因子扫描等继续可用）：
  from core.earnings import prefetch_earnings, has_upcoming_earnings
  if has_upcoming_earnings('NVDA', within_days=2):
      # 跳过买入

数据来源：
  - 主源：yfinance Ticker.get_earnings_dates(limit=8)（含美东时间戳，可区分 BMO/AMC 与历史/未来财报）
  - 兜底：yfinance Ticker.calendar['Earnings Date']（仅日期，timing='UNKNOWN'）
缓存：data/.earnings_detail_cache.pkl（TTL 12 小时）
失败降级：网络/解析失败时放行，不因数据缺失误杀买入
"""
from __future__ import annotations

import pickle
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yfinance as yf

from core.market_calendar import count_us_trading_days_between, et_today

_ET = ZoneInfo('America/New_York')
_CACHE_FILE = Path('.earnings_cache.pkl')
_DETAIL_CACHE_FILE = Path('data/.earnings_detail_cache.pkl')
_CACHE_TTL = timedelta(hours=12)


def _load_cache(path: Path = _CACHE_FILE) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, 'rb') as f:
            stored = pickle.load(f)
        if datetime.now() - stored.get('_time', datetime.min) >= _CACHE_TTL:
            return {}
        return stored.get('data', {})
    except Exception:
        return {}


def _save_cache(data: dict, path: Path = _CACHE_FILE) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'wb') as f:
            pickle.dump({'_time': datetime.now(), 'data': data}, f)
    except Exception:
        pass


def _parse_event_timestamp(raw_ts) -> tuple[date | None, str]:
    """将 yfinance 返回的 Timestamp / datetime / date 解析为 (美东日期, BMO/AMC/UNKNOWN)。"""
    if raw_ts is None:
        return None, 'UNKNOWN'
    try:
        if hasattr(raw_ts, 'to_pydatetime'):
            dt = raw_ts.to_pydatetime()
        elif isinstance(raw_ts, datetime):
            dt = raw_ts
        elif isinstance(raw_ts, date):
            return raw_ts, 'UNKNOWN'
        else:
            return None, 'UNKNOWN'
    except Exception:
        return None, 'UNKNOWN'

    if dt.tzinfo is not None:
        dt_et = dt.astimezone(_ET)
    else:
        dt_et = dt

    d = dt_et.date()
    # 00:00 通常表示数据源只有日期、无具体盘前/盘后时段
    if dt_et.hour == 0 and dt_et.minute == 0 and dt_et.second == 0:
        return d, 'UNKNOWN'
    if dt_et.hour < 12:
        return d, 'BMO'
    if dt_et.hour >= 16:
        return d, 'AMC'
    return d, 'UNKNOWN'


def _merge_events(events: list[dict]) -> list[dict]:
    """按日期去重合并，同一天优先保留非 UNKNOWN 的 timing，按日期升序返回。"""
    by_date: dict[date, str] = {}
    for ev in events:
        d = ev.get('date')
        t = ev.get('timing', 'UNKNOWN')
        if not isinstance(d, date):
            continue
        prev = by_date.get(d)
        if prev is None or (prev == 'UNKNOWN' and t != 'UNKNOWN'):
            by_date[d] = t
    return [{'date': d, 'timing': by_date[d]} for d in sorted(by_date)]


def _fetch_earnings_events(symbol: str) -> list[dict]:
    """抓取某标的近期（含过去与未来）财报事件列表：[{'date': date, 'timing': 'BMO'|'AMC'|'UNKNOWN'}]。"""
    events: list[dict] = []
    ticker = yf.Ticker(symbol)

    # 1. 主源：get_earnings_dates（带时间戳，含近期刚发布的和未来预定的财报）
    try:
        df = ticker.get_earnings_dates(limit=8)
        if df is not None and not df.empty:
            for ts in df.index:
                d, timing = _parse_event_timestamp(ts)
                if d is not None:
                    events.append({'date': d, 'timing': timing})
    except Exception:
        pass

    # 2. 兜底/补充：calendar['Earnings Date']
    try:
        cal = ticker.calendar
        if cal:
            ed = cal.get('Earnings Date')
            if ed is not None:
                if not isinstance(ed, list):
                    ed = [ed]
                for item in ed:
                    d, timing = _parse_event_timestamp(item)
                    if d is not None:
                        events.append({'date': d, 'timing': timing})
    except Exception:
        pass

    return _merge_events(events)


def _fetch_earnings_date(symbol: str) -> date | None:
    """返回最近一次未来（含今日，按美东日期）财报日期，获取失败返回 None。"""
    today = et_today()
    events = _fetch_earnings_events(symbol)
    future = [ev['date'] for ev in events if ev['date'] >= today]
    return min(future) if future else None


def get_earnings_events(symbol: str) -> list[dict]:
    """查询单只标的的财报事件列表（带 12h 缓存）。"""
    sym = symbol.upper()
    cache = _load_cache(_DETAIL_CACHE_FILE)
    if sym in cache:
        return cache[sym]
    events = _fetch_earnings_events(sym)
    cache[sym] = events
    _save_cache(cache, _DETAIL_CACHE_FILE)
    return events


def prefetch_earnings_detail(symbols: list[str]) -> dict[str, list[dict]]:
    """批量预取带 BMO/AMC 的财报事件列表并写入缓存。"""
    cache = _load_cache(_DETAIL_CACHE_FILE)
    syms = [s.upper() for s in symbols]
    missing = [s for s in dict.fromkeys(syms) if s not in cache]
    for sym in missing:
        cache[sym] = _fetch_earnings_events(sym)
    if missing:
        _save_cache(cache, _DETAIL_CACHE_FILE)
    return {s: cache.get(s, []) for s in syms}


def check_earnings_block(
    symbol: str,
    avoid_days: int = 2,
    post_cooldown_days: int = 1,
    today_et: date | None = None,
) -> tuple[bool, str]:
    """检查买入端是否应因财报窗口拦截（严格按美东交易日与 BMO/AMC 判定）。

    规则：
      1. 刚发财报冷却（post_cooldown_days > 0）：
         - 今日 BMO 刚发布 → 今日为第 1 个消化交易日，拦截；
         - 过去刚发布且为 AMC（或时段 UNKNOWN）且距今交易日数 <= post_cooldown_days → 拦截；
         - 过去刚发布且为 BMO 且距今交易日数 < post_cooldown_days → 拦截。
      2. 未来财报回避（avoid_days > 0）：
         - 今日 AMC 或时段 UNKNOWN → 拦截；
         - 未来财报距今交易日数 <= avoid_days → 拦截。

    返回 (blocked: bool, reason: str)；无数据时保守放行 (False, '')。
    """
    if avoid_days <= 0 and post_cooldown_days <= 0:
        return False, ''

    today = today_et or et_today()
    events = get_earnings_events(symbol)
    if not events:
        return False, ''

    # 1. 先检查刚发财报冷却期（昨日 AMC / 今日 BMO 等）
    if post_cooldown_days > 0:
        for ev in events:
            ed = ev['date']
            timing = ev.get('timing', 'UNKNOWN')
            if ed == today and timing == 'BMO':
                return True, f"今日盘前(BMO)刚发财报，冷却 {post_cooldown_days} 个交易日"
            if ed < today:
                past_td = count_us_trading_days_between(ed, today)
                if past_td <= 0:
                    continue
                if timing == 'AMC' and past_td <= post_cooldown_days:
                    day_lbl = '昨夜盘后' if past_td == 1 else f'{past_td}个交易日前盘后'
                    return True, f"{day_lbl}(AMC,{ed.strftime('%m-%d')})刚发财报，冷却 {post_cooldown_days} 个交易日"
                if timing == 'UNKNOWN' and past_td <= post_cooldown_days:
                    day_lbl = '上一交易日' if past_td == 1 else f'{past_td}个交易日前'
                    return True, f"{day_lbl}({ed.strftime('%m-%d')})刚发财报(时段未知)，冷却 {post_cooldown_days} 个交易日"
                if timing == 'BMO' and past_td < post_cooldown_days:
                    return True, f"{past_td}个交易日前盘前(BMO,{ed.strftime('%m-%d')})刚发财报，冷却 {post_cooldown_days} 个交易日"

    # 2. 再检查即将到来的财报前瞻回避
    if avoid_days > 0:
        for ev in events:
            ed = ev['date']
            timing = ev.get('timing', 'UNKNOWN')
            if ed == today and timing in ('AMC', 'UNKNOWN'):
                lbl = '盘后(AMC)' if timing == 'AMC' else '(时段未知)'
                return True, f"今日{lbl}将发财报，回避开新仓"
            if ed > today:
                fwd_td = count_us_trading_days_between(today, ed)
                if 0 < fwd_td <= avoid_days:
                    t_suffix = f" {timing}" if timing != 'UNKNOWN' else ''
                    return True, f"距财报仅 {fwd_td} 个交易日 ({ed.strftime('%m-%d')}{t_suffix})"

    return False, ''


def format_holding_earnings_badge(
    symbol: str,
    warn_days: int = 5,
    today_et: date | None = None,
) -> str:
    """为持仓生成醒目的财报倒计时/刚发布提示标签（仅提示，不触发自动卖出）。"""
    today = today_et or et_today()
    events = get_earnings_events(symbol)
    if not events:
        return ''

    # 优先提示今日或昨夜刚发布财报
    for ev in events:
        ed = ev['date']
        timing = ev.get('timing', 'UNKNOWN')
        if ed == today:
            if timing == 'BMO':
                return "⚠️ 财报: 今日盘前(BMO)已发布"
            if timing == 'AMC':
                return "⚠️ 财报: 今日盘后(AMC)发布"
            return "⚠️ 财报: 今日发布(时段未知)"
        if ed < today:
            past_td = count_us_trading_days_between(ed, today)
            if past_td == 1 and timing in ('AMC', 'UNKNOWN'):
                lbl = '昨夜盘后(AMC)' if timing == 'AMC' else f"上一交易日({ed.strftime('%m-%d')})"
                return f"⚠️ 财报: {lbl}刚发布"

    # 其次提示未来 warn_days 个交易日内最近一次财报
    if warn_days > 0:
        for ev in events:
            ed = ev['date']
            timing = ev.get('timing', 'UNKNOWN')
            if ed > today:
                fwd_td = count_us_trading_days_between(today, ed)
                if 0 < fwd_td <= warn_days:
                    t_suffix = f" {timing}" if timing != 'UNKNOWN' else ''
                    return f"⚠️ 财报: 距今 {fwd_td} 交易日 ({ed.strftime('%m-%d')}{t_suffix})"
                break

    return ''


def has_upcoming_earnings(symbol: str, within_days: int = 2) -> bool:
    """
    检查 symbol 是否在 within_days 个美股交易日内有财报（向后兼容接口）。

    - 获取失败时返回 False（保守降级，不误杀）
    - 统一使用美东日期，消除北京时间跨零点导致的日期错位
    """
    if within_days <= 0:
        return False

    blocked, _ = check_earnings_block(symbol, avoid_days=within_days, post_cooldown_days=0)
    return blocked


def prefetch_earnings(symbols: list[str]) -> dict[str, date | None]:
    """
    批量预取未来最近一次财报日期（向后兼容接口，返回 {symbol: date | None}）。
    内部复用 detail 缓存，避免重复联网。
    """
    today = et_today()
    detail_map = prefetch_earnings_detail(symbols)
    result: dict[str, date | None] = {}
    for s in symbols:
        events = detail_map.get(s.upper(), [])
        future = [ev['date'] for ev in events if ev['date'] >= today]
        result[s] = min(future) if future else None
    return result
