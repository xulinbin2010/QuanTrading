"""任务调度服务层：APScheduler + subprocess 执行器"""
from __future__ import annotations
import re
import sys
import os
import shlex
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import signal
import subprocess
import threading
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from core.database import Database

# 项目根目录
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
UV = os.environ.get('UV_BIN') or 'uv'
PYTHON = f'{shlex.quote(UV)} run --locked --no-dev python'


def _legacy_python_args(command: str) -> list[str] | None:
    """返回旧 Python 入口后的参数；非旧入口返回 None。"""
    try:
        parts = shlex.split(command)
    except ValueError:
        return None
    if len(parts) < 2:
        return None
    executable = parts[0]
    if (executable in {'python', 'python3', 'python3.12'}
            or executable.endswith('/.venv/bin/python')
            or executable.endswith('/bin/python')):
        return parts[1:]
    return None


def _uv_python_args(command: str) -> list[str] | None:
    """返回 uv runner 中 python 后的参数，用于默认任务命令迁移。"""
    try:
        parts = shlex.split(command)
    except ValueError:
        return None
    try:
        python_index = parts.index('python')
    except ValueError:
        return None
    if python_index == 0 or not (parts[0] == 'uv' or parts[0].endswith('/uv')):
        return None
    return parts[python_index + 1:]


def _needs_runner_migration(old_command: str, new_command: str) -> bool:
    """迁移默认任务的旧 runner；仅改变 runner，不改变脚本参数。"""
    old_args = _command_python_args(old_command)
    new_args = _uv_python_args(new_command)
    if old_args is None or new_args is None or old_args != new_args:
        return False
    try:
        return shlex.join(shlex.split(old_command)) != shlex.join(shlex.split(new_command))
    except ValueError:
        return False


def _command_python_args(command: str) -> list[str] | None:
    """提取 legacy Python 或 uv Python runner 后的参数。"""
    return _legacy_python_args(command) or _uv_python_args(command)


def _migrate_legacy_command(command: str) -> str | None:
    """将数据库中遗留的 `.venv/bin/python ...` 改为 uv runner。"""
    args = _legacy_python_args(command)
    if args is None:
        return None
    return f'{PYTHON} {shlex.join(args)}'

# 调度器单实例锁：跨进程互斥，保证同一时刻只有一个进程真正启动 APScheduler。
# 防止 uvicorn --reload 残留的孤儿 worker / 多开实例各起一个调度器导致定时任务重复执行
# （尤其 auto_trader 重复下单）。抢不到锁的进程只服务 API、不跑调度。
_SCHED_LOCK_PATH = os.path.join(ROOT, 'data', '.scheduler.lock')

# 预设任务（混合时区）：
#   美股开盘时段任务（见 NY_TASKS）cron 按【美东时间】书写，trigger 用 America/New_York，自动夏/冬令时；
#   收盘后批处理 / 维护任务 cron 按【北京时间】书写，trigger 用 Asia/Shanghai。
# 预设任务（全部采用北京时间，按每日执行时间线排列）：
#   05:00 系统日志与执行记录清理
#   07:00 美股收盘后行情补齐（SP500+NDX+关键ETF + 空洞检测，冬令时美东 18:00 避开盘后未定稿窗口）
#   07:10 风险快照预热（风险温度计 + 美股杠杆压力，落盘供「风险监控」秒开）
#   07:15 本地模拟盘按最新本地行情推进调仓（不重复联网）
#   08:00-17:00 罗素2000 分批错峰补齐（非正盘时段每小时 1 次共 10 次，每次最多 220 只防限流）
#   15:35 A股收盘后三板块行情补齐（主板/创业板/科创板 + 空洞检测）
#   15:50 A股本地模拟盘按最新本地行情推进调仓（不重复联网）
#   周六 07:30 美股全库深度健康检查与自动修复
DEFAULT_TASKS = [
    {
        'task_id':  'data_update',
        'name':     '美股行情补齐（SP500+NDX+关键ETF）',
        'command':  f'{PYTHON} -m core.data_store --universe sp500+ndx --include-key-etfs --check-gaps',
        'cron_expr': '0 7 * * 2-6',    # 北京 周二至六 07:00（美股收盘后 2~3 小时，避开盘后脏 K 线窗口）
        'enabled':  False,
        'category': 'data',
        'market':   'us',
        'description': '增量补齐 SP500+NDX 及关键宽基指数与行业 ETF 日线 K 线，并对照 SPY 日历修复中间缺失交易日空洞；服务停开多日后手动点击即可一次补全。',
    },
    {
        'task_id':  'risk_snapshot',
        'name':     '风险快照预热（温度计 + 美股杠杆压力）',
        'command':  f'{PYTHON} -m web.services.risk_svc --refresh',
        'cron_expr': '10 7 * * 2-6',   # 北京 周二至六 07:10（紧随 07:00 美股行情补齐之后）
        'enabled':  False,
        'category': 'data',
        'market':   'us',
        'description': '预计算风险温度计（VIX 期限结构 / 市场广度 / 龙头 RS）与美股杠杆压力快照并落盘，让「风险监控」页面打开即秒开（FINRA 月度融资数据默认 7 天缓存）。',
    },
    {
        'task_id':  'russell2000_data_update',
        'name':     '美股行情补齐（罗素2000·分批）',
        'command':  f'{PYTHON} -m core.data_store --universe russell2000 --max-symbols 220 --skip-stale-days 30',
        'cron_expr': '0 8-17 * * 2-6', # 北京 周二至六 08:00-17:00 每小时 1 次（非正盘共 10 次）
        'enabled':  False,
        'category': 'data',
        'market':   'us',
        'description': '美股非正盘时段每小时分批补齐罗素 2000（每次最多 220 只活跃股、跳过超 30 天停牌/退市股），10 轮覆盖全池并规避上游限流；补齐后剩余整点自动零网络跳过。',
    },
    {
        'task_id':  'cn_data_update',
        'name':     'A股行情补齐（主板/创业板/科创板）',
        'command':  f'{PYTHON} -m core.cn_data_store --board all --check-gaps',
        'cron_expr': '35 15 * * 1-5',  # 北京 周一至五 15:35（A股收盘后）
        'enabled':  False,
        'category': 'data',
        'market':   'cn',
        'description': '按最近已收盘交易日增量同步沪深主板、创业板、科创板及基准指数（HS300/CYB/KC50）前复权日线，自动补齐丢失交易日并记忆历史停牌日。',
    },
    {
        'task_id':  'cn_paper_trader',
        'name':     'A股模拟盘（收盘后自动推进）',
        'command':  f'{PYTHON} -m web.services.lab_svc --step --market cn --no-update',
        'cron_expr': '50 15 * * 1-5',  # 北京 周一至五 15:50（紧随 15:35 A股行情补齐之后）
        'enabled':  True,
        'category': 'strategy',
        'market':   'cn',
        'description': '复用本地最新 A 股行情推进所有运行中 A 股模拟盘组合至最新交易日，严格模拟 T+1、涨跌停、整手与税费，更新持仓、成交与净值快照。',
    },
    {
        'task_id':  'data_health_check',
        'name':     '美股数据深度健康检查（每周）',
        'command':  f'{PYTHON} -m tools.data_health --fix --no-volume',
        'cron_expr': '30 7 * * 6',     # 北京 每周六 07:30（全库深度巡检修复）
        'enabled':  False,
        'category': 'data',
        'market':   'us',
        'description': '每周全库扫描本地缓存（历史缺失、拆股/复权价格偏移、数据空洞与异常 Parquet），自动重建修复并清理陈旧 pkl 缓存。',
    },
    {
        'task_id':  'paper_trader',
        'name':     '美股模拟盘（收盘后自动推进）',
        'command':  f'{PYTHON} -m web.services.lab_svc --step --market us --no-update',
        'cron_expr': '15 7 * * 2-6',   # 北京 周二至六 07:15（紧随 07:00 美股行情补齐之后）
        'enabled':  False,
        'category': 'strategy',
        'market':   'us',
        'description': '复用本地最新美股行情推进所有运行中美股模拟盘组合至最新交易日，更新持仓、成交与净值快照（不再重复联网拉取）。',
    },
    {
        'task_id':  'log_cleanup',
        'name':     '系统清理（日志3天+执行记录）',
        'command':  f'{PYTHON} -m tools.clean_logs --days 3',
        'cron_expr': '0 5 * * *',      # 北京 每天 05:00（低活跃时段）
        'enabled':  False,
        'category': 'maintenance',
        'market':   'common',
        'description': '删除 logs/ 下超过 3 天的过期日志文件及 task_runs 执行记录（自动保护 trading.log、server.log 及运行中任务）。',
    },
]

_DEFAULT_META: dict[str, dict] = {t['task_id']: t for t in DEFAULT_TASKS}
US_DATA_TASK_IDS: tuple[str, ...] = ('data_update', 'russell2000_data_update', 'data_health_check')
CN_DATA_TASK_IDS: tuple[str, ...] = ('cn_data_update',)
DATA_TASK_IDS: tuple[str, ...] = US_DATA_TASK_IDS + CN_DATA_TASK_IDS
VALID_MARKETS: tuple[str, ...] = ('us', 'cn')
VALID_TASK_MARKETS: tuple[str, ...] = ('us', 'cn', 'common')


def _normalize_market_filter(market: str | None) -> str | None:
    if market is None or str(market).strip() == '':
        return None
    m = str(market).strip().lower()
    if m not in VALID_MARKETS:
        raise ValueError(f"不支持的市场标识：{market}（可选：us / cn）")
    return m


def _normalize_task_market(market: str | None) -> str | None:
    if market is None or str(market).strip() == '':
        return None
    m = str(market).strip().lower()
    if m not in VALID_TASK_MARKETS:
        raise ValueError(f"不支持的任务归属市场：{market}（可选：us / cn / common）")
    return m


def _infer_task_market(task_id: str, command: str = '', stored_market: str | None = None) -> str:
    meta = _DEFAULT_META.get(task_id)
    if meta and meta.get('market') in VALID_TASK_MARKETS:
        return meta['market']
    sm = (stored_market or '').strip().lower()
    if sm in VALID_TASK_MARKETS:
        return sm
    tid = task_id.lower()
    cmd = (command or '').lower()
    if tid.startswith('cn_') or 'cn_data_store' in cmd or '--market cn' in cmd:
        return 'cn'
    if 'data_store' in cmd or 'data_health' in cmd or 'risk_svc' in cmd or '--market us' in cmd:
        return 'us'
    return 'common'

# 旧默认命令参数 → 自动升级到最新默认命令与名称（仅命中未被用户自定义修改过的旧默认参数）
_LEGACY_DEFAULT_ARGS: dict[str, list[list[str]]] = {
    'data_update': [
        ['-m', 'core.data_store', '--universe', 'sp500'],
        ['-m', 'core.data_store', '--universe', 'sp500+ndx'],
    ],
    'cn_data_update': [
        ['-m', 'core.cn_data_store', '--board', 'all'],
    ],
    'paper_trader': [
        ['-m', 'web.services.paper_portfolio_svc', '--step'],
        ['-m', 'web.services.paper_portfolio_svc', '--step', '--no-update'],
    ],
    'cn_paper_trader': [
        ['-m', 'web.services.cn_paper_portfolio_svc', '--step', '--no-update'],
        ['-m', 'web.services.cn_paper_portfolio_svc', '--step'],
    ],
}

# 已下线的定时任务（旧实盘 / IB 自动下单 / 重复扫描 / 已下线板块），启动时从 scheduled_tasks 自动清理
DEPRECATED_TASK_IDS = {
    'dry_run', 'auto_trader', 'stop_exits', 'confirm_fills',
    'ib_premarket_preview', 'ib_morning_exits', 'ib_morning_entries', 'ib_confirm_fills',
    'sp500_scanner', 'market_scan',
    'core_intel_cards', 'ai_ipo_discover', 'social_buzz',
    'astock_update', 'astock_refresh', 'production_signals',
    'ai_scan_intraday', 'ai_discover',
}

# 依赖美股交易时段的任务（当前全部预设任务统一按北京时间调度，保留空集合以兼容自定义美东任务扩展）
NY_TASKS: set[str] = set()

# 历史默认 cron 自动迁移：{task_id: {旧值: 新值}}，按 task_id 限定避免误伤用户自定义 cron
_MIGRATE: dict[str, dict[str, str]] = {
    'data_update': {
        '0 23 * * 1-5': '0 7 * * 2-6',
        '15 6 * * 2-6': '0 7 * * 2-6',
    },
    'risk_snapshot': {
        '25 6 * * 2-6': '10 7 * * 2-6',
    },
    'paper_trader': {
        '15 6 * * 2-6': '15 7 * * 2-6',
        '30 6 * * 2-6': '15 7 * * 2-6',
    },
    'cn_data_update': {
        '40 15 * * 1-5': '35 15 * * 1-5',
    },
    'data_health_check': {
        '30 7 * * 2-6':  '30 7 * * 6',
        '15 10 * * 1-5': '30 7 * * 6',
    },
}

# 历史默认名称自动刷新
_LEGACY_DEFAULT_NAMES: dict[str, set[str]] = {
    'data_update': {'历史数据更新'},
    'cn_data_update': {'A股分板块行情更新（主板/创业板/科创板）'},
    'data_health_check': {'数据健康检查与修复', '美股数据健康检查与修复'},
    'log_cleanup': {'日志清理（删除3天前日志+执行记录）', '数据清理（日志3天+订单30天）'},
    'paper_trader': {'本地模拟盘（收盘后自动调仓）', '美股策略实验室（收盘后自动推进）'},
    'cn_paper_trader': {'A股模拟盘（收盘后自动调仓）', 'A股策略实验室（收盘后自动推进）'},
}


def _fmt_ts(val) -> str | None:
    """将 datetime 或 ISO 字符串统一格式化为 'YYYY-MM-DD HH:MM:SS'，None 返回 None。"""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime('%Y-%m-%d %H:%M:%S')
    return str(val)[:19]


class SchedulerService:
    def __init__(self):
        self.scheduler = BackgroundScheduler(timezone='Asia/Shanghai')
        self._local = threading.local()  # 每个线程独立 DB 连接，避免 sqlite3 并发 segfault
        self._lock = threading.Lock()
        self._lock_fp = None             # 单实例文件锁的 fd（持有期间不关闭）
        # 进程内活跃任务表：防重、支持取消、防止僵尸清理误杀长耗时补数任务
        self._active_procs: dict[int, subprocess.Popen] = {}
        self._active_tasks: dict[str, int] = {}
        self._cancelled_runs: set[int] = set()

    def _acquire_singleton_lock(self) -> bool:
        """抢占跨进程单实例锁（flock 非阻塞）。抢到返回 True 并持有 fd 直到进程退出。"""
        import fcntl
        try:
            fp = open(_SCHED_LOCK_PATH, 'w')
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.write(str(os.getpid()))
            fp.flush()
            self._lock_fp = fp          # 保持引用，进程存活期间不释放
            return True
        except (OSError, BlockingIOError):
            try:
                fp.close()
            except Exception:
                pass
            return False

    def _get_db(self) -> Database:
        if not hasattr(self._local, 'db'):
            self._local.db = Database()
            self._local.db.connect()
        return self._local.db

    def start(self):
        """启动调度器，加载 DB 中的任务（受单实例锁保护，抢不到则只服务 API 不调度）"""
        import logging
        if not self._acquire_singleton_lock():
            logging.getLogger(__name__).warning(
                "[scheduler] 调度锁被其它进程持有（多开/--reload 残留 worker？），"
                "本进程仅服务 API，不启动调度器，避免定时任务重复执行")
            return
        self._seed_defaults()
        # 服务刚启动时，数据库中所有遗留 running 记录必然已无对应子进程，立即全部清理
        n = self._get_db().reap_zombie_runs(timeout_minutes=0)
        if n:
            import logging
            logging.getLogger(__name__).warning(f"[scheduler] 启动时清理 {n} 条僵尸 running 记录")
        self._reload_jobs()
        # 每分钟定期清理异常超时记录（严格排除仍在运行中的活跃子进程，避免误杀长耗时补数任务）
        self.scheduler.add_job(
            func=self._reap_zombies,
            trigger='interval',
            minutes=1,
            id='__reap_zombies__',
            replace_existing=True,
        )
        self.scheduler.start()

    def _reap_zombies(self):
        with self._lock:
            active_run_ids = set(self._active_procs.keys()) | set(self._active_tasks.values())
        self._get_db().reap_zombie_runs(timeout_minutes=65, exclude_run_ids=active_run_ids)

    def stop(self):
        try:
            if self.scheduler.running:
                self.scheduler.shutdown(wait=False)
        except Exception:
            pass
        # 优雅终止本进程启动的所有活跃任务子进程组
        with self._lock:
            procs = list(self._active_procs.values())
        for proc in procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        # 释放单实例锁
        if self._lock_fp is not None:
            try:
                self._lock_fp.close()   # 关闭即释放 flock
            except Exception:
                pass
            self._lock_fp = None

    def _seed_defaults(self):
        """写入预设任务；清理已下线任务定义并做必要的 cron 迁移"""
        db = self._get_db()
        existing = {row[0]: row for row in db.get_tasks()}
        for dep_id in DEPRECATED_TASK_IDS:
            if dep_id in existing:
                db.delete_task(dep_id)
                existing.pop(dep_id, None)
        for t in DEFAULT_TASKS:
            tid = t['task_id']
            if tid not in existing:
                db.upsert_task(
                    task_id=tid,
                    name=t['name'],
                    command=t['command'],
                    cron_expr=t['cron_expr'],
                    enabled=t['enabled'],
                    market=t['market'],
                )
            else:
                old_name = existing[tid][1]
                old_command = existing[tid][2]
                old_cron = existing[tid][3]
                old_enabled = existing[tid][4]
                old_market = existing[tid][7] if len(existing[tid]) > 7 else ''

                next_name = old_name
                next_command = old_command
                next_cron = old_cron
                next_market = t['market']

                # 1. 命令升级（仅升级未被用户魔改的旧默认命令或旧 runner）
                if (_command_python_args(old_command) in _LEGACY_DEFAULT_ARGS.get(tid, [])
                        or _needs_runner_migration(old_command, t['command'])):
                    next_command = t['command']

                # 2. Cron 升级（仅升级命中历史默认 cron 表的值，保留用户自定义 cron）
                migrate_cron = _MIGRATE.get(tid, {})
                if old_cron in migrate_cron:
                    next_cron = migrate_cron[old_cron]

                # 3. 名称刷新（仅刷新旧默认名称，保留用户自定义名称）
                if old_name in _LEGACY_DEFAULT_NAMES.get(tid, set()):
                    next_name = t['name']

                if (next_name, next_command, next_cron, next_market) != (old_name, old_command, old_cron, old_market):
                    db.upsert_task(
                        task_id=tid,
                        name=next_name,
                        command=next_command,
                        cron_expr=next_cron,
                        enabled=old_enabled,
                        market=next_market,
                    )

        # 用户在 UI 中创建的自定义任务也不能继续依赖已失效的 .venv runner。
        # 只替换解释器前缀，保留脚本、参数、cron 和 enabled 状态。
        for row in db.get_tasks():
            task_id, name, command, cron_expr, enabled = row[:5]
            migrated_command = _migrate_legacy_command(command)
            if migrated_command is not None:
                db.upsert_task(
                    task_id=task_id,
                    name=name,
                    command=migrated_command,
                    cron_expr=cron_expr,
                    enabled=enabled,
                )

    def _reload_jobs(self):
        """从 DB 重新加载所有启用的 job"""
        self.scheduler.remove_all_jobs()
        db = self._get_db()
        for row in db.get_tasks():
            # task_id, name, command, cron_expr, enabled, created_at, updated_at
            task_id, name, command, cron_expr, enabled = row[:5]
            if enabled:
                self._add_job(task_id, command, cron_expr)

    def _build_cron_trigger(self, task_id: str, cron_expr: str) -> CronTrigger:
        tz = 'America/New_York' if task_id in NY_TASKS else 'Asia/Shanghai'
        return build_cron_trigger(cron_expr, tz=tz)

    def _add_job(self, task_id: str, command: str, cron_expr: str):
        try:
            trigger = self._build_cron_trigger(task_id, cron_expr)
        except ValueError:
            return
        self.scheduler.add_job(
            func=self._execute_task,
            trigger=trigger,
            args=[task_id, command],
            id=task_id,
            replace_existing=True,
        )

    def _invalidate_web_caches_for_task(self, task_id: str) -> None:
        """子进程执行完数据/扫描类任务后，同步失效 Web 主进程内存缓存，避免页面仍读到旧结果。"""
        try:
            if task_id in ('data_update', 'russell2000_data_update', 'data_health_check'):
                from web.services import factor_svc, lab_svc, risk_svc
                factor_svc.invalidate_cache()
                risk_svc.invalidate_cache()
                lab_svc.invalidate_cache()
            elif task_id == 'paper_trader':
                from web.services import lab_svc
                lab_svc.invalidate_cache()
            elif task_id == 'risk_snapshot':
                from web.services import leverage_monitor_svc, risk_svc
                risk_svc.invalidate_cache()
                leverage_monitor_svc.invalidate_cache()
            elif task_id == 'market_scan':
                from web.services import factor_svc
                # market_scan 子进程已将最新结果写入文件缓存，只需清内存缓存让主进程重读
                with factor_svc._scan_lock:
                    factor_svc._scan_cache.clear()
            elif task_id in ('cn_data_update', 'cn_paper_trader'):
                from web.services import cn_scan_svc, lab_svc
                cn_scan_svc.invalidate_cn_scan_cache()
                lab_svc.invalidate_cache()
        except Exception:
            pass

    def _execute_task(self, task_id: str, command: str, run_id: int = None):
        """在子进程执行任务，记录日志到 DB。run_id 由调用方预先创建时传入。
        注意：后台线程使用独立的 DB 连接，避免与主线程 cursor 竞争。"""
        import logging
        db = Database()
        db.connect()
        # 定时触发时若同任务已在运行，跳过本次避免并发写冲突
        if run_id is None:
            with self._lock:
                if task_id in self._active_tasks:
                    logging.getLogger(__name__).info(
                        "[scheduler] 任务 %s 已在运行中（run_id=%s），跳过本次重复触发",
                        task_id, self._active_tasks[task_id],
                    )
                    db.close()
                    return
                run_id = db.start_task_run(task_id)
                self._active_tasks[task_id] = run_id

        log_lines: list[str] = []
        exit_code = -1
        proc: subprocess.Popen | None = None
        timed_out = threading.Event()
        watchdog: threading.Timer | None = None

        def _kill_on_timeout():
            timed_out.set()
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                # 宽限 5 秒后强杀，确保关闭 stdout 解除主循环阻塞
                try:
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass

        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
            with self._lock:
                self._active_procs[run_id] = proc
            watchdog = threading.Timer(3600.0, _kill_on_timeout)
            watchdog.daemon = True
            watchdog.start()
            pending: list[str] = []
            assert proc.stdout is not None
            for line in proc.stdout:
                log_lines.append(line)
                pending.append(line)
                if len(pending) >= 10:          # 每 10 行实时写一次 DB
                    db.append_run_log(run_id, ''.join(pending))
                    pending.clear()
            if pending:                          # 剩余不足 10 行
                db.append_run_log(run_id, ''.join(pending))
            proc.wait(timeout=30)
            if timed_out.is_set():
                log_lines.append("\n[SCHEDULER ERROR] 任务运行超过 60 分钟，已强制终止\n")
                exit_code = -9
            else:
                exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            _kill_on_timeout()
            log_lines.append("\n[SCHEDULER ERROR] 任务运行超过 60 分钟，已强制终止\n")
            exit_code = -9
        except Exception as e:
            log_lines.append(f"[SCHEDULER ERROR] {e}\n")
            exit_code = -1
        finally:
            if watchdog is not None:
                watchdog.cancel()
            was_cancelled = False
            with self._lock:
                self._active_procs.pop(run_id, None)
                if self._active_tasks.get(task_id) == run_id:
                    self._active_tasks.pop(task_id, None)
                if run_id in self._cancelled_runs:
                    self._cancelled_runs.discard(run_id)
                    was_cancelled = True
            if was_cancelled:
                log_lines.append("\n[CANCELLED] 任务已被用户手动终止\n")
                exit_code = -15
            try:
                db.finish_task_run(run_id, exit_code, ''.join(log_lines))
            finally:
                db.close()
            self._invalidate_web_caches_for_task(task_id)

    # ── 公开 API ────────────────────────────────────────────

    def get_tasks(self, market: str | None = None) -> list[dict]:
        from zoneinfo import ZoneInfo
        market_filter = _normalize_market_filter(market)
        db = self._get_db()
        rows = db.get_tasks()
        last_runs = db.get_last_runs_per_task()  # 单次批量查询，替代 N+1
        cst = ZoneInfo('Asia/Shanghai')
        with self._lock:
            active_snapshot = dict(self._active_tasks)
        result = []
        for row in rows:
            task_id, name, command, cron_expr, enabled, created_at, updated_at = row[:7]
            stored_market = row[7] if len(row) > 7 else ''
            task_market = _infer_task_market(task_id, command, stored_market)
            if market_filter is not None and task_market not in (market_filter, 'common'):
                continue
            job = self.scheduler.get_job(task_id)
            next_run = None
            if job and job.next_run_time:
                next_run = job.next_run_time.astimezone(cst).strftime('%Y-%m-%d %H:%M 北京')
            last_run = None
            r = last_runs.get(task_id)
            if r:
                last_run = {
                    'id': r[1],
                    'started_at': _fmt_ts(r[2]),
                    'status': r[3],
                }
            meta = _DEFAULT_META.get(task_id, {})
            active_run_id = active_snapshot.get(task_id)
            result.append({
                'task_id':        task_id,
                'name':           name,
                'command':        command,
                'cron_expr':      cron_expr,
                'enabled':        bool(enabled),
                'next_run':       next_run,
                'last_run':       last_run,
                'tz':             'America/New_York' if task_id in NY_TASKS else 'Asia/Shanghai',
                'category':       meta.get('category', 'custom'),
                'market':         task_market,
                'description':    meta.get('description', ''),
                'builtin':        task_id in _DEFAULT_META,
                'is_running':     active_run_id is not None or (last_run is not None and last_run['status'] == 'running'),
                'running_run_id': active_run_id or (last_run['id'] if (last_run and last_run['status'] == 'running') else None),
            })
        return result

    def upsert_task(self, task_id: str, name: str, command: str,
                    cron_expr: str, enabled: bool, market: str | None = None) -> dict:
        norm_market = _normalize_task_market(market)
        if task_id in _DEFAULT_META:
            norm_market = _DEFAULT_META[task_id]['market']
        # 写入 DB 前先校验 cron 表达式合法性
        if cron_expr and cron_expr.strip():
            self._build_cron_trigger(task_id, cron_expr)
        elif enabled:
            raise ValueError("启用定时任务时 cron 表达式不能为空")
        db = self._get_db()
        db.upsert_task(task_id, name, command, cron_expr, enabled, market=norm_market)
        if enabled:
            self._add_job(task_id, command, cron_expr)
        else:
            try:
                self.scheduler.remove_job(task_id)
            except Exception:
                pass
        return {'task_id': task_id, 'status': 'ok'}

    def delete_task(self, task_id: str):
        db = self._get_db()
        db.delete_task(task_id)
        try:
            self.scheduler.remove_job(task_id)
        except Exception:
            pass

    def run_now(self, task_id: str) -> dict:
        """立即在后台线程执行任务。同一任务运行中时拒绝重复启动；预先写入 running 记录保证前端立即可见。"""
        db = self._get_db()
        rows = db.get_tasks()
        task = next((r for r in rows if r[0] == task_id), None)
        if task is None:
            raise ValueError(f"任务 {task_id} 不存在")
        command = task[2]
        with self._lock:
            existing = self._active_tasks.get(task_id)
            if existing is not None:
                return {'task_id': task_id, 'status': 'already_running', 'run_id': existing}
            # 在主线程预先创建 run 记录（status=running），前端刷新时立即可见
            run_id = db.start_task_run(task_id)
            self._active_tasks[task_id] = run_id
        t = threading.Thread(
            target=self._execute_task,
            args=[task_id, command, run_id],
            daemon=True,
        )
        t.start()
        return {'task_id': task_id, 'status': 'triggered', 'run_id': run_id}

    def cancel_task(self, task_id: str) -> dict:
        """终止指定正在运行的任务子进程。"""
        with self._lock:
            run_id = self._active_tasks.get(task_id)
            proc = self._active_procs.get(run_id) if run_id is not None else None
            if run_id is not None:
                self._cancelled_runs.add(run_id)
        if run_id is None:
            return {'task_id': task_id, 'status': 'not_running'}
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        return {'task_id': task_id, 'status': 'cancelling', 'run_id': run_id}

    def get_data_status(self, market: str | None = None) -> dict:
        """纯本地秒级汇总行情新鲜度及数据任务运行状态。
        支持按 market='us'|'cn' 按需隔离查询：查 A股时不碰美股数据，查美股时不碰 A股数据。"""
        market_filter = _normalize_market_filter(market)
        us = None
        cn = None

        if market_filter in (None, 'us'):
            from web.services import data_sync_svc
            us = data_sync_svc.get_data_freshness('sp500+ndx')

        if market_filter in (None, 'cn'):
            from web.services import cn_sync_svc
            cn_boards = {
                board: cn_sync_svc.get_cn_freshness(board)
                for board in ('main', 'chinext', 'star')
            }
            cn_needs_sync = any(bool(v.get('needs_sync')) for v in cn_boards.values())
            cn_max_lag = max(
                (int(v.get('lag_trading_days') or 0) for v in cn_boards.values() if v.get('needs_sync')),
                default=0,
            )
            cn = {
                'boards': cn_boards,
                'needs_sync': cn_needs_sync,
                'max_lag_trading_days': cn_max_lag,
                'total_behind': sum(int(v.get('behind_recent_count') or 0) for v in cn_boards.values()),
                'total_missing': sum(int(v.get('missing_count') or 0) for v in cn_boards.values()),
                'total_unfillable': sum(int(v.get('unfillable_count') or 0) for v in cn_boards.values()),
                'total_long_stale': sum(int(v.get('long_stale_count') or 0) for v in cn_boards.values()),
            }

        allowed_data_ids = (
            US_DATA_TASK_IDS if market_filter == 'us'
            else CN_DATA_TASK_IDS if market_filter == 'cn'
            else DATA_TASK_IDS
        )
        with self._lock:
            active_data = {
                tid: rid for tid, rid in self._active_tasks.items()
                if tid in allowed_data_ids
            }
        return {
            'us': us,
            'cn': cn,
            'running_data_tasks': active_data,
        }

    def get_runs(self, task_id: str = None, limit: int = 50, market: str | None = None) -> list[dict]:
        market_filter = _normalize_market_filter(market)
        db = self._get_db()
        allowed_task_ids: list[str] | None = None
        if market_filter is not None:
            allowed_task_ids = [
                row[0] for row in db.get_tasks()
                if _infer_task_market(row[0], row[2], row[7] if len(row) > 7 else '') in (market_filter, 'common')
            ]
        rows = db.get_task_runs(task_id=task_id, limit=limit, task_ids=allowed_task_ids)
        result = []
        for r in rows:
            # id, task_id, name, started_at, finished_at, status, exit_code, duration_s
            result.append({
                'id':          r[0],
                'task_id':     r[1],
                'task_name':   r[2] or r[1],
                'started_at':  _fmt_ts(r[3]),
                'finished_at': _fmt_ts(r[4]),
                'status':      r[5],
                'exit_code':   r[6],
                'duration_s':  r[7],
            })
        return result

    def delete_run(self, run_id: int):
        self._get_db().delete_task_run(run_id)

    def get_run_log(self, run_id: int) -> str:
        return self._get_db().get_run_log(run_id)


def build_cron_trigger(cron_expr: str, tz: str = 'Asia/Shanghai') -> CronTrigger:
    """将 5 字段 POSIX cron 表达式解析为 APScheduler CronTrigger（全站单一实现）。"""
    parts = (cron_expr or '').strip().split()
    if len(parts) != 5:
        raise ValueError(f"无效的 cron 表达式（需 5 个字段）：{cron_expr}")
    mn, hr, dm, mo, dw = parts
    return CronTrigger(
        minute=mn,
        hour=hr,
        day=dm,
        month=mo,
        day_of_week=re.sub(r'\d+', lambda m: str((int(m.group()) - 1) % 7), dw) if dw != '*' else dw,
        timezone=tz,
    )


def preview_cron(expr: str, count: int = 5, tz: str = 'Asia/Shanghai') -> dict:
    """返回 cron 表达式未来 N 次执行时间（按 tz 解析，统一换算成北京时间显示）。"""
    from datetime import timedelta, timezone
    from zoneinfo import ZoneInfo

    try:
        trigger = build_cron_trigger(expr, tz=tz)
        cst = ZoneInfo('Asia/Shanghai')
        t = datetime.now(tz=timezone.utc)
        times: list[str] = []
        for _ in range(count):
            t = trigger.get_next_fire_time(None, t)
            if t is None:
                break
            times.append(t.astimezone(cst).strftime('%Y-%m-%d %H:%M'))
            t = t + timedelta(minutes=1)
        return {'times': times}
    except Exception as e:
        return {'times': [], 'error': str(e)}


# 全局单例
_svc: SchedulerService | None = None


def get_scheduler() -> SchedulerService:
    global _svc
    if _svc is None:
        _svc = SchedulerService()
    return _svc
