"""系统配置服务层：封装 SQLite config_store 读写、校验与 config.reload()。"""
from __future__ import annotations

from pathlib import Path
import threading

from dotenv import dotenv_values

import config as cfg
from core.database import Database

_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = _ROOT / '.env'
_db_local = threading.local()
# 测试可覆写钩子（生产为 None，每个工作线程独立连接避免游标竞争）
_db: Database | None = None

# Web「系统配置」页隐藏的参数：
# - INSIDER_* / ENTRY_*_BOOST_MAX：旧命令行/内部排序细项
# - INTRADAY_*：仅根目录 IB 命令行脚本使用，Web 本地模拟盘与回测不涉及
# - FACTOR_*：由回测页动态因子选择管理，不堆叠在系统配置页
_HIDDEN_WEB_KEYS = {
    'INSIDER_DAYS',
    'INSIDER_MIN_VALUE_K',
    'INTRADAY_MAX_GAP_UP',
    'INTRADAY_MAX_GAP_DOWN',
    'INTRADAY_LIMIT_BUFFER',
    'ENTRY_VOL_BOOST_MAX',
    'ENTRY_PROXIMITY_BOOST_MAX',
    'ENTRY_INSIDER_BOOST_MAX',
}

# 参数元数据：category + description（覆盖 config._DEFAULTS 中的简短说明）
_META: dict[str, tuple[str, str]] = {
    # 风控
    'MAX_POSITIONS':           ('风控', '同时最多持有只数'),
    'POSITION_PCT':            ('风控', '每仓占净值比例（如 0.15 = 15%）'),
    'MAX_PER_SECTOR':          ('风控', '同 GICS 行业最多持有只数'),
    'TARGET_RISK_PER_POS':     ('风控', '每仓目标风险比例（ATR 止损反算仓位）'),
    'INITIAL_CASH':            ('风控', '回测与模拟盘默认初始资金（美元）'),
    # 止损
    'STOP_LOSS_PCT':           ('止损', '固定硬止损线（跌破入场价此幅度卖出）'),
    'ATR_STOP_MULTIPLIER':     ('止损', 'ATR 自适应止损倍数（入场价 − N×ATR14）'),
    'ATR_STOP_FLOOR':          ('止损', 'ATR 止损最大亏损下限（防止高波动股止损过宽）'),
    'TRAIL_STOP_ACTIVATE_PCT': ('止损', '浮盈超过此比例后启用移动止损'),
    'TRAIL_STOP_PCT':          ('止损', '从峰值回撤超过此比例触发移动止损'),
    'TRAIL_STOP_TIER1_THRESHOLD': ('止损', '分级移动止损第二档浮盈门槛'),
    'TRAIL_STOP_TIER1_PCT':       ('止损', '浮盈达第二档时从峰值回撤触发幅度'),
    'TRAIL_STOP_TIER2_THRESHOLD': ('止损', '分级移动止损第三档浮盈门槛'),
    'TRAIL_STOP_TIER2_PCT':       ('止损', '浮盈达第三档时从峰值回撤触发幅度（最紧）'),
    'RS_DECAY_ENABLED':        ('止损', 'RS 衰退止盈开关（跑输 SPY 超过阈值时主动止盈）'),
    'RS_DECAY_THRESHOLD':      ('止损', 'RS 低于此值视为衰退（如 -0.03 = 跑输 SPY 3%）'),
    'RS_DECAY_MIN_PROFIT':     ('止损', 'RS 衰退止盈最低浮盈门槛'),
    'TIME_STOP_DAYS':          ('止损', '时间止损观察期（交易日，0=禁用）'),
    'TIME_STOP_MIN_RETURN':    ('止损', '时间止损最低盈利门槛'),
    'EMA_STOP_PERIOD':         ('止损', 'EMA 破位止损周期（收盘跌破 EMA-N 出场，0=禁用）'),
    # 熔断
    'SPY_BRAKE_PERIOD':        ('熔断', 'SPY 观察窗口（交易日数）'),
    'SPY_BRAKE_PCT':           ('熔断', 'SPY 近 N 日跌超此幅度时暂停买入'),
    'VIX_BRAKE_LEVEL':         ('熔断', 'VIX 收盘超过此值时暂停新建仓'),
    'BREADTH_MIN_PCT':         ('熔断', 'S&P500 站上 MA200 比例下限'),
    'BREADTH_MAX_POS':         ('熔断', '市场宽度不足时最多持仓数'),
    # 过滤
    'MIN_CAP_B':               ('过滤', '最小市值（十亿美元）'),
    'MAX_CAP_B':               ('过滤', '最大市值（十亿美元）'),
    'DENY_INDUSTRIES':         ('过滤', '拒绝行业关键词（逗号分隔，子串匹配）'),
    'FUND_FILTER_ENABLED':     ('过滤', '是否启用基本面硬门槛筛选'),
    'FUND_MIN_ROE':            ('过滤', 'ROE 最低门槛（0.0 = 排除亏损公司）'),
    'FUND_MAX_DE':             ('过滤', '负债权益比上限（2.0 = D/E ≤ 200%）'),
    'FUND_MIN_REV_GROWTH':     ('过滤', '营收增长最低门槛（-0.20 = 排除断崖下跌）'),
    'EARNINGS_AVOID_DAYS':         ('过滤', '财报前 N 个交易日内不开新仓（0=禁用）'),
    'EARNINGS_POST_COOLDOWN_DAYS': ('过滤', '财报发布后冷却交易日数（0=禁用）'),
    # 策略与撮合
    'VOL_SHRINK_RATIO':        ('策略', '量价背离判定：成交量低于均量 × 此值触发'),
    'MAX_ENTRY_SLIPPAGE':      ('策略', '开盘买入滑点保护：跳空超过昨收 +N% 放弃买入'),
    # MSS 市场强度自适应
    'MSS_BULL_THRESHOLD':      ('MSS', 'MSS ≥ 此值视为强牛市'),
    'MSS_BEAR_THRESHOLD':      ('MSS', 'MSS < 此值视为弱势/熊市（收紧止损与仓位）'),
    'MSS_BULL_MAX_POS':        ('MSS', '强牛市最大持仓只数'),
    'MSS_BULL_TRAIL_ACTIVATE': ('MSS', '强牛市移动止损激活浮盈门槛'),
    'MSS_BULL_TRAIL_PCT':      ('MSS', '强牛市移动止损峰值回撤幅度'),
    'MSS_BEAR_MAX_POS':        ('MSS', '弱势市场最大持仓只数上限'),
    'MSS_BEAR_TRAIL_ACTIVATE': ('MSS', '弱势市场移动止损激活浮盈门槛'),
    'MSS_BEAR_TRAIL_PCT':      ('MSS', '弱势市场移动止损峰值回撤幅度'),
}


def get_db(override_db: Database | None = None) -> Database:
    if override_db is not None:
        return override_db
    if _db is not None:
        return _db
    inst = getattr(_db_local, 'db', None)
    if inst is None:
        inst = Database()
        inst.connect()
        _db_local.db = inst
    return inst


def normalize_value(raw_val, typ) -> tuple[str, str]:
    """校验并规范化参数值为落库字符串，返回 (normalized_str, type_name)。"""
    s = str(raw_val).strip()
    if typ is bool:
        low = s.lower()
        if low in ('true', '1', 'yes'):
            return 'true', 'bool'
        if low in ('false', '0', 'no'):
            return 'false', 'bool'
        raise ValueError('期望布尔值 (true / false)')
    if typ is list:
        if isinstance(raw_val, list):
            parts = [str(x).strip() for x in raw_val if str(x).strip()]
        else:
            parts = [x.strip() for x in s.split(',') if x.strip()]
        return ', '.join(parts), 'list'
    if typ is int:
        return str(int(s)), 'int'
    if typ is float:
        return str(float(s)), 'float'
    return str(typ(s)), typ.__name__


def get_config(*, db: Database | None = None) -> dict:
    """返回完整配置：策略参数 + 本地存储路径。"""
    conn_db = get_db(db)
    db_vals = {r[0]: r[1] for r in conn_db.get_all_config()}

    strategy = []
    for key, (default, typ, default_category, default_description) in cfg._DEFAULTS.items():
        if key in _HIDDEN_WEB_KEYS or key.startswith('FACTOR_'):
            continue
        category, description = _META.get(key, (default_category, default_description))
        default_display = ', '.join(default) if isinstance(default, list) else (
            'true' if default is True else 'false' if default is False else default
        )
        raw_val = db_vals.get(key, str(default_display))
        if typ is bool:
            raw_val = 'true' if str(raw_val).strip().lower() in ('true', '1', 'yes') else 'false'
        strategy.append({
            'key':         key,
            'value':       raw_val,
            'default':     default_display,
            'type':        'list' if isinstance(default, list) else typ.__name__,
            'category':    category,
            'description': description,
        })

    env = dotenv_values(_ENV_FILE)
    connection = [
        {'group': 'SQLite', 'key': 'DB_PATH', 'value': env.get('DB_PATH', cfg.DB_PATH), 'readonly': True},
    ]
    return {'strategy': strategy, 'connection': connection}


def update_config(params: list[dict], *, db: Database | None = None) -> dict:
    """批量校验并更新策略参数，写入 DB 后立即热刷新 config。"""
    errors: list[str] = []
    validated: list[tuple[str, str, str, str, str]] = []
    for item in params:
        key = item.get('key')
        value = item.get('value')
        if key not in cfg._DEFAULTS:
            errors.append(f'未知参数: {key}')
            continue
        _, typ, default_cat, default_desc = cfg._DEFAULTS[key]
        try:
            norm_str, type_name = normalize_value(value, typ)
        except (ValueError, TypeError) as exc:
            errors.append(f'{key}: {exc}')
            continue
        category, description = _META.get(key, (default_cat, default_desc))
        validated.append((key, norm_str, type_name, category, description))
    if errors:
        raise ValueError('; '.join(errors))
    conn_db = get_db(db)
    for key, norm_str, type_name, category, description in validated:
        conn_db.set_config(key, norm_str, type_name, category, description)
    cfg.reload()
    return {'status': 'ok', 'updated': len(validated)}


def reload_config() -> dict:
    cfg.reload()
    return {'status': 'ok'}
