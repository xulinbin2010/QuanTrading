import os
import sqlite3
import threading
from dotenv import load_dotenv

load_dotenv()

_CONFIG_LOCK = threading.RLock()

# ── SQLite ─────────────────────────────────────────────────────
DB_PATH = os.getenv('DB_PATH', 'data/quantrading.db')

# ── IB Gateway ────────────────────────────────────────────────
IB_HOST      = os.getenv('IB_HOST', '127.0.0.1')
IB_PORT      = int(os.getenv('IB_PORT', '4002'))
IB_CLIENT_ID = int(os.getenv('IB_CLIENT_ID', '1'))
# Web 连接默认使用主策略 clientId+10；需要与 IB Gateway 的 Master API client ID 对齐。
# 单独暴露环境变量，避免网页服务与其他本机工具意外复用同一个 clientId。
IB_WEB_CLIENT_ID = int(os.getenv('IB_WEB_CLIENT_ID', str(IB_CLIENT_ID + 10)))
IB_TIMEOUT   = int(os.getenv('IB_TIMEOUT', '60'))

# ── 策略/风控参数默认值（从 DB config_store 覆盖）──────────────
# 格式：key -> (default, typ, category, description)
_DEFAULTS: dict[str, tuple] = {
    # 风控
    'MAX_POSITIONS':              (6,      int,   '风控', '同时最多持有只数'),
    'POSITION_PCT':               (0.15,   float, '风控', '每仓占净值比例（如 0.15 = 15%）'),
    'MAX_PER_SECTOR':             (3,      int,   '风控', '同 GICS 行业最多持有只数'),
    'TARGET_RISK_PER_POS':        (0.03,   float, '风控', '每仓目标风险比例（ATR 止损反算仓位）'),
    'INITIAL_CASH':               (60000,  int,   '风控', '回测与模拟盘默认初始资金（美元）'),
    # 止损
    'STOP_LOSS_PCT':              (-0.15,  float, '止损', '固定硬止损线（跌破入场价此幅度卖出）'),
    'DISASTER_STOP_PCT':          (-0.25,  float, '止损', '极端灾备止损线'),
    'ATR_STOP_MULTIPLIER':        (2.5,    float, '止损', 'ATR 自适应止损倍数（入场价 − N×ATR14）'),
    'ATR_STOP_FLOOR':             (-0.20,  float, '止损', 'ATR 止损最大亏损下限（防止高波动股止损过宽）'),
    'TRAIL_STOP_ACTIVATE_PCT':    (0.08,   float, '止损', '浮盈超过此比例后启用移动止损'),
    'TRAIL_STOP_PCT':             (-0.07,  float, '止损', '从峰值回撤超过此比例触发移动止损'),
    'TRAIL_STOP_TIER1_THRESHOLD': (0.20,   float, '止损', '分级移动止损第二档浮盈门槛'),
    'TRAIL_STOP_TIER1_PCT':       (-0.06,  float, '止损', '浮盈达第二档时从峰值回撤触发幅度'),
    'TRAIL_STOP_TIER2_THRESHOLD': (0.35,   float, '止损', '分级移动止损第三档浮盈门槛'),
    'TRAIL_STOP_TIER2_PCT':       (-0.04,  float, '止损', '浮盈达第三档时从峰值回撤触发幅度（最紧）'),
    'RS_DECAY_ENABLED':           (True,   bool,  '止损', 'RS 衰退止盈开关（跑输 SPY 超过阈值时主动止盈）'),
    'RS_DECAY_THRESHOLD':         (-0.03,  float, '止损', 'RS 低于此值视为衰退（如 -0.03 = 跑输 SPY 3%）'),
    'RS_DECAY_MIN_PROFIT':        (0.10,   float, '止损', 'RS 衰退止盈最低浮盈门槛'),
    'TIME_STOP_DAYS':             (20,     int,   '止损', '时间止损观察期（交易日，0=禁用）'),
    'TIME_STOP_MIN_RETURN':       (0.05,   float, '止损', '时间止损最低盈利门槛'),
    'EMA_STOP_PERIOD':            (0,      int,   '止损', 'EMA 破位止损周期（收盘跌破 EMA-N 出场，0=禁用）'),
    # 熔断
    'SPY_BRAKE_PERIOD':           (20,     int,   '熔断', 'SPY 观察窗口（交易日数）'),
    'SPY_BRAKE_PCT':              (-0.08,  float, '熔断', 'SPY 近 N 日跌超此幅度时暂停买入'),
    'VIX_BRAKE_LEVEL':            (30.0,   float, '熔断', 'VIX 收盘超过此值时暂停新建仓'),
    'BREADTH_MIN_PCT':            (0.35,   float, '熔断', 'S&P500 站上 MA200 比例下限'),
    'BREADTH_MAX_POS':            (4,      int,   '熔断', '市场宽度不足时最多持仓数'),
    # 过滤
    'MIN_CAP_B':                  (10.0,   float, '过滤', '最小市值（十亿美元）'),
    'MAX_CAP_B':                  (5000.0, float, '过滤', '最大市值（十亿美元）'),
    'DENY_INDUSTRIES':            ([],     list,  '过滤', '拒绝行业关键词（逗号分隔，子串匹配）'),
    'FUND_FILTER_ENABLED':        (True,   bool,  '过滤', '是否启用基本面硬门槛筛选'),
    'FUND_MIN_ROE':               (0.0,    float, '过滤', 'ROE 最低门槛（0.0 = 排除亏损公司）'),
    'FUND_MAX_DE':                (2.0,    float, '过滤', '负债权益比上限（2.0 = D/E ≤ 200%）'),
    'FUND_MIN_REV_GROWTH':        (-0.20,  float, '过滤', '营收增长最低门槛（-0.20 = 排除断崖下跌）'),
    'EARNINGS_AVOID_DAYS':        (2,      int,   '过滤', '财报前 N 个交易日内不开新仓（0=禁用）'),
    'EARNINGS_POST_COOLDOWN_DAYS': (0,     int,   '过滤', '财报发布后冷却交易日数（0=禁用）'),
    # 策略与撮合
    'VOL_SHRINK_RATIO':           (0.7,    float, '策略', '量价背离判定：成交量低于均量 × 此值触发'),
    'MAX_ENTRY_SLIPPAGE':         (0.01,   float, '策略', '开盘买入滑点保护：跳空超过昨收 +N% 放弃买入'),
    # MSS 市场强度自适应
    'MSS_BULL_THRESHOLD':         (0.5,    float, 'MSS',  'MSS ≥ 此值视为强牛市'),
    'MSS_BEAR_THRESHOLD':         (0.0,    float, 'MSS',  'MSS < 此值视为弱势/熊市（收紧止损与仓位）'),
    'MSS_BULL_MAX_POS':           (8,      int,   'MSS',  '强牛市最大持仓只数'),
    'MSS_BULL_TRAIL_ACTIVATE':    (0.15,   float, 'MSS',  '强牛市移动止损激活浮盈门槛'),
    'MSS_BULL_TRAIL_PCT':         (-0.10,  float, 'MSS',  '强牛市移动止损峰值回撤幅度'),
    'MSS_BEAR_MAX_POS':           (4,      int,   'MSS',  '弱势市场最大持仓只数上限'),
    'MSS_BEAR_TRAIL_ACTIVATE':    (0.06,   float, 'MSS',  '弱势市场移动止损激活浮盈门槛'),
    'MSS_BEAR_TRAIL_PCT':         (-0.06,  float, 'MSS',  '弱势市场移动止损峰值回撤幅度'),
    # 旧命令行保留项（Web 配置页自动隐藏）
    'INSIDER_DAYS':               (30,     int,   '过滤', '内幕买入回看天数'),
    'INSIDER_MIN_VALUE_K':        (100,    int,   '过滤', '内幕买入最低金额（千美元）'),
}

_DENY_INDUSTRIES_DEFAULT: list[str] = []


def _coerce(value, typ):
    if typ is bool:
        return str(value).strip().lower() in ('true', '1', 'yes')
    if typ is list:
        if isinstance(value, list):
            return [str(x).strip() for x in value if str(x).strip()]
        return [x.strip() for x in str(value).split(',') if x.strip()]
    return typ(value)


def _load_from_db() -> dict:
    if not os.path.exists(DB_PATH):
        return {}
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        conn.execute('PRAGMA busy_timeout=5000')
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM config_store")
        return {k: v for k, v in cur.fetchall()}
    except sqlite3.OperationalError as exc:
        if 'no such table' in str(exc).lower():
            return {}
        raise
    finally:
        conn.close()


def _init_globals():
    global CASH_RESERVE_PCT
    with _CONFIG_LOCK:
        db_vals = _load_from_db()
        staged: dict[str, object] = {}
        for key, spec in _DEFAULTS.items():
            default, typ = spec[0], spec[1]
            if key in db_vals:
                val = _coerce(db_vals[key], typ)
            else:
                val = list(default) if isinstance(default, list) else default
            staged[key] = val
        staged['CASH_RESERVE_PCT'] = 1 - staged['MAX_POSITIONS'] * staged['POSITION_PCT']  # type: ignore[operator]
        globals().update(staged)


try:
    _init_globals()
except Exception:
    # 启动期若 DB 瞬时异常，至少保证模块默认常量可用，不阻塞 import
    for _k, _spec in _DEFAULTS.items():
        globals().setdefault(_k, list(_spec[0]) if isinstance(_spec[0], list) else _spec[0])
    CASH_RESERVE_PCT = 1 - globals()['MAX_POSITIONS'] * globals()['POSITION_PCT']


def get_param(key: str):
    """从 DB 读取单个参数，不存在返回 None"""
    if not os.path.exists(DB_PATH):
        return None
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH, timeout=5)
        conn.execute('PRAGMA busy_timeout=5000')
        cur = conn.cursor()
        cur.execute("SELECT value FROM config_store WHERE key = ?", (key,))
        row = cur.fetchone()
        return row[0] if row else None
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()


# 兼容旧版调用
get = get_param
reload = _init_globals


def set_param(key: str, value) -> bool:
    """写入参数到 DB config_store"""
    conn = None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=5)
        conn.isolation_level = None
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute("""
            CREATE TABLE IF NOT EXISTS config_store (
                key TEXT PRIMARY KEY, value TEXT NOT NULL,
                type TEXT DEFAULT 'str', category TEXT,
                description TEXT, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT INTO config_store (key, value, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
        """, (key, str(value)))
        return True
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()
