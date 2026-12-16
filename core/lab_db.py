"""策略实验室统一 SQLite 持久化层（lab_portfolios / lab_positions / lab_trades / lab_snapshots）。

特点：
  - 单文件 SQLite 统一管理美股与 A 股多实验组合，与旧 paper_* / cn_paper_* 表完全解耦。
  - 启动首次连接时幂等迁移旧 paper_*（id=1 美股主组合）与 cn_paper_*（id=2 A股主组合），
    旧表只读保留不删除、不修改。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import config
from core.cn_market import get_board_config
from core.engine.market_rules import calc_us_commission
from core.engine.types import BulletState, DailySnapshot, PositionState, TradeFill

_CST = ZoneInfo('Asia/Shanghai')


def _now_cst() -> str:
    return datetime.now(_CST).strftime('%Y-%m-%d %H:%M:%S')


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


class LabDatabase:
    """管理策略实验室多组合账本、持仓、成交与每日净值快照。"""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or config.DB_PATH
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._migrated = False

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute('SELECT 1')
                    if not self._migrated:
                        self.migrate_legacy_tables_if_needed(self._conn)
                        self._migrated = True
                    return self._conn
                except Exception:
                    self._conn = None

            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.isolation_level = None  # autocommit; explicit BEGIN/COMMIT for transactions
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            self._init_schema(conn)
            self.migrate_legacy_tables_if_needed(conn)
            self._migrated = True
            self._conn = conn
            return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
                self._migrated = False

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS lab_portfolios (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                name                TEXT NOT NULL,
                market              TEXT NOT NULL,
                strategy_id         TEXT NOT NULL,
                status              TEXT NOT NULL DEFAULT 'running',
                is_primary          INTEGER NOT NULL DEFAULT 0,
                universe            TEXT NOT NULL,
                initial_cash        REAL NOT NULL,
                cash                REAL NOT NULL,
                bullet_cash         REAL NOT NULL DEFAULT 0.0,
                bullet_state_json   TEXT NOT NULL DEFAULT '{}',
                params_json         TEXT NOT NULL DEFAULT '{}',
                plugins_json        TEXT NOT NULL DEFAULT '{}',
                start_date          TEXT NOT NULL,
                forward_start_date  TEXT NOT NULL,
                last_run_date       TEXT,
                eval_day_counter    INTEGER NOT NULL DEFAULT 0,
                created_at          TEXT NOT NULL,
                updated_at          TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_lab_portfolios_market
                ON lab_portfolios(market, status, is_primary DESC, id ASC);

            CREATE TABLE IF NOT EXISTS lab_positions (
                portfolio_id        INTEGER NOT NULL,
                symbol              TEXT NOT NULL,
                sleeve              TEXT NOT NULL DEFAULT 'main',
                name                TEXT NOT NULL DEFAULT '',
                shares              INTEGER NOT NULL,
                avg_cost            REAL NOT NULL,
                buy_commission      REAL NOT NULL DEFAULT 0.0,
                entry_date          TEXT NOT NULL,
                peak_price          REAL NOT NULL,
                last_close          REAL,
                atr_at_entry        REAL,
                pool_name           TEXT,
                sector              TEXT,
                industry            TEXT,
                pending_exit_reason TEXT,
                PRIMARY KEY (portfolio_id, symbol, sleeve)
            );

            CREATE TABLE IF NOT EXISTS lab_trades (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                portfolio_id        INTEGER NOT NULL,
                trade_date          TEXT NOT NULL,
                symbol              TEXT NOT NULL,
                name                TEXT NOT NULL DEFAULT '',
                sleeve              TEXT NOT NULL DEFAULT 'main',
                action              TEXT NOT NULL,
                shares              INTEGER NOT NULL,
                price               REAL NOT NULL,
                commission          REAL NOT NULL DEFAULT 0.0,
                pnl                 REAL,
                ret                 REAL,
                reason              TEXT,
                pool_name           TEXT,
                is_warmup           INTEGER NOT NULL DEFAULT 0,
                created_at          TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_lab_trades_pid_date
                ON lab_trades(portfolio_id, trade_date DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_lab_trades_pid_sym
                ON lab_trades(portfolio_id, symbol, id DESC);

            CREATE TABLE IF NOT EXISTS lab_snapshots (
                portfolio_id        INTEGER NOT NULL,
                snapshot_date       TEXT NOT NULL,
                net_liquidation     REAL NOT NULL,
                cash                REAL NOT NULL,
                market_value        REAL NOT NULL,
                bullet_cash         REAL NOT NULL DEFAULT 0.0,
                bullet_market_value REAL NOT NULL DEFAULT 0.0,
                unrealized_pnl      REAL NOT NULL,
                realized_pnl        REAL NOT NULL,
                bullet_realized_pnl REAL NOT NULL DEFAULT 0.0,
                bench_close         REAL,
                regime_state        TEXT,
                positions_count     INTEGER NOT NULL DEFAULT 0,
                is_warmup           INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (portfolio_id, snapshot_date)
            );
        """)

    # ── 旧单账户模拟盘无损迁移（只读旧表，事务幂等） ────────────

    def migrate_legacy_tables_if_needed(self, conn: sqlite3.Connection) -> bool:
        """若 lab_portfolios 为空且存在旧模拟盘表记录，则无损迁移为 1 号（美股）与 2 号（A股）组合。"""
        cnt_row = conn.execute('SELECT COUNT(*) AS c FROM lab_portfolios').fetchone()
        if cnt_row and int(cnt_row['c']) > 0:
            return False

        has_us = _table_exists(conn, 'paper_account')
        has_cn = _table_exists(conn, 'cn_paper_account')
        if not has_us and not has_cn:
            return False

        us_acc = conn.execute('SELECT * FROM paper_account WHERE id = 1').fetchone() if has_us else None
        cn_acc = conn.execute('SELECT * FROM cn_paper_account WHERE id = 1').fetchone() if has_cn else None
        if us_acc is None and cn_acc is None:
            return False

        from strategies.registry import snapshot_cn_default_params, snapshot_us_default_params

        now = _now_cst()
        conn.execute('BEGIN')
        try:
            if us_acc is not None:
                u = dict(us_acc)
                strat = 'rs_momentum' if u.get('strategy') in (None, '', 'ai_momentum', 'rs_momentum') else str(u['strategy'])
                univ = 'sp500+ndx' if (u.get('universe') or '').lower() in ('', 'ai', 'sp500', 'nasdaq100', 'ndx') else str(u['universe'])
                params_json = json.dumps(snapshot_us_default_params(), ensure_ascii=False)
                plugins_json = json.dumps({
                    'panic_bullet': {'enabled': False, 'reserve_pct': 0.10},
                    'us_exit_mode': {'mode': 'legacy'},
                }, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO lab_portfolios (
                        id, name, market, strategy_id, status, is_primary, universe,
                        initial_cash, cash, bullet_cash, bullet_state_json,
                        params_json, plugins_json, start_date, forward_start_date,
                        last_run_date, eval_day_counter, created_at, updated_at
                    ) VALUES (1, ?, 'us', ?, 'running', 1, ?, ?, ?, 0.0, '{}', ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        '美股主组合 · RS动量',
                        strat,
                        univ,
                        float(u['initial_cash']),
                        float(u['cash']),
                        params_json,
                        plugins_json,
                        str(u['start_date']),
                        str(u['start_date']),
                        u.get('last_run_date'),
                        str(u.get('created_at') or now),
                        str(u.get('updated_at') or now),
                    ),
                )
                if _table_exists(conn, 'paper_positions'):
                    for pr in conn.execute('SELECT * FROM paper_positions').fetchall():
                        p = dict(pr)
                        b_comm = calc_us_commission(int(p['shares']), float(p['avg_cost']), is_sell=False)
                        conn.execute(
                            """
                            INSERT INTO lab_positions (
                                portfolio_id, symbol, sleeve, name, shares, avg_cost, buy_commission,
                                entry_date, peak_price, last_close, atr_at_entry, pool_name,
                                sector, industry, pending_exit_reason
                            ) VALUES (1, ?, 'main', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                            """,
                            (
                                p['symbol'],
                                p['symbol'],
                                int(p['shares']),
                                float(p['avg_cost']),
                                b_comm,
                                p['entry_date'],
                                float(p['peak_price']),
                                float(p['avg_cost']),
                                p.get('atr_at_entry'),
                                p.get('pool_name'),
                                p.get('sector'),
                                p.get('industry'),
                            ),
                        )
                if _table_exists(conn, 'paper_trades'):
                    for tr in conn.execute('SELECT * FROM paper_trades ORDER BY id ASC').fetchall():
                        t = dict(tr)
                        conn.execute(
                            """
                            INSERT INTO lab_trades (
                                portfolio_id, trade_date, symbol, name, sleeve, action,
                                shares, price, commission, pnl, ret, reason, pool_name,
                                is_warmup, created_at
                            ) VALUES (1, ?, ?, ?, 'main', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                            """,
                            (
                                t['trade_date'], t['symbol'], t['symbol'], t['action'],
                                int(t['shares']), float(t['price']), float(t.get('commission') or 0.0),
                                t.get('pnl'), t.get('ret'), t.get('reason'), t.get('pool_name'),
                                str(t.get('created_at') or now),
                            ),
                        )
                if _table_exists(conn, 'paper_snapshots'):
                    for sr in conn.execute('SELECT * FROM paper_snapshots ORDER BY snapshot_date ASC').fetchall():
                        s = dict(sr)
                        conn.execute(
                            """
                            INSERT INTO lab_snapshots (
                                portfolio_id, snapshot_date, net_liquidation, cash, market_value,
                                bullet_cash, bullet_market_value, unrealized_pnl, realized_pnl,
                                bullet_realized_pnl, bench_close, regime_state, positions_count, is_warmup
                            ) VALUES (1, ?, ?, ?, ?, 0.0, 0.0, ?, ?, 0.0, ?, NULL, ?, 0)
                            """,
                            (
                                s['snapshot_date'], float(s['net_liquidation']), float(s['cash']),
                                float(s['market_value']), float(s['unrealized_pnl']),
                                float(s['realized_pnl']), s.get('spy_close'),
                                int(s.get('positions_count') or 0),
                            ),
                        )

            if cn_acc is not None:
                c = dict(cn_acc)
                board = str(c.get('board') or 'main')
                strat = str(c.get('strategy') or 'cn_rs_momentum')
                bcfg = get_board_config(board)
                strat_label = 'RS动量' if strat == 'cn_rs_momentum' else '周期轮动'
                cn_name = f"A股主组合 · {bcfg['short_name']}{strat_label}"
                cn_params = snapshot_cn_default_params(board, {
                    'max_positions': int(c['max_positions']),
                    'position_pct': float(c['position_pct']),
                    'rebalance_days': int(c['rebalance_days']),
                    'rotation_top_n': int(c.get('rotation_top_n') or c['max_positions']),
                })
                bear_mode = 'strict_zero' if bool(c.get('regime_enabled', 1)) else 'off'
                cn_plugins = {
                    'cn_regime': {
                        'bear_mode': bear_mode,
                        'force_flat_in_bear': bool(c.get('force_flat_in_bear', 0)),
                    }
                }
                cn_id = 2 if us_acc is not None else 1
                conn.execute(
                    """
                    INSERT INTO lab_portfolios (
                        id, name, market, strategy_id, status, is_primary, universe,
                        initial_cash, cash, bullet_cash, bullet_state_json,
                        params_json, plugins_json, start_date, forward_start_date,
                        last_run_date, eval_day_counter, created_at, updated_at
                    ) VALUES (?, ?, 'cn', ?, 'running', 1, ?, ?, ?, 0.0, '{}', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cn_id,
                        cn_name,
                        strat,
                        board,
                        float(c['initial_cash']),
                        float(c['cash']),
                        json.dumps(cn_params, ensure_ascii=False),
                        json.dumps(cn_plugins, ensure_ascii=False),
                        str(c['start_date']),
                        str(c['start_date']),
                        c.get('last_run_date'),
                        int(c.get('eval_day_counter') or 0),
                        str(c.get('created_at') or now),
                        str(c.get('updated_at') or now),
                    ),
                )
                if _table_exists(conn, 'cn_paper_positions'):
                    for pr in conn.execute('SELECT * FROM cn_paper_positions').fetchall():
                        p = dict(pr)
                        conn.execute(
                            """
                            INSERT INTO lab_positions (
                                portfolio_id, symbol, sleeve, name, shares, avg_cost, buy_commission,
                                entry_date, peak_price, last_close, atr_at_entry, pool_name,
                                sector, industry, pending_exit_reason
                            ) VALUES (?, ?, 'main', ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)
                            """,
                            (
                                cn_id,
                                p['symbol'],
                                p.get('name') or p['symbol'],
                                int(p['shares']),
                                float(p['avg_cost']),
                                float(p.get('buy_commission') or 0.0),
                                p['entry_date'],
                                float(p['peak_price']),
                                float(p['avg_cost']),
                                p.get('atr_at_entry'),
                                p.get('pending_exit_reason'),
                            ),
                        )
                if _table_exists(conn, 'cn_paper_trades'):
                    for tr in conn.execute('SELECT * FROM cn_paper_trades ORDER BY id ASC').fetchall():
                        t = dict(tr)
                        conn.execute(
                            """
                            INSERT INTO lab_trades (
                                portfolio_id, trade_date, symbol, name, sleeve, action,
                                shares, price, commission, pnl, ret, reason, pool_name,
                                is_warmup, created_at
                            ) VALUES (?, ?, ?, ?, 'main', ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?)
                            """,
                            (
                                cn_id,
                                t['trade_date'], t['symbol'], t.get('name') or t['symbol'],
                                t['action'], int(t['shares']), float(t['price']),
                                float(t.get('commission') or 0.0), t.get('pnl'), t.get('ret'),
                                t.get('reason'), str(t.get('created_at') or now),
                            ),
                        )
                if _table_exists(conn, 'cn_paper_snapshots'):
                    for sr in conn.execute('SELECT * FROM cn_paper_snapshots ORDER BY snapshot_date ASC').fetchall():
                        s = dict(sr)
                        conn.execute(
                            """
                            INSERT INTO lab_snapshots (
                                portfolio_id, snapshot_date, net_liquidation, cash, market_value,
                                bullet_cash, bullet_market_value, unrealized_pnl, realized_pnl,
                                bullet_realized_pnl, bench_close, regime_state, positions_count, is_warmup
                            ) VALUES (?, ?, ?, ?, ?, 0.0, 0.0, ?, ?, 0.0, ?, ?, ?, 0)
                            """,
                            (
                                cn_id,
                                s['snapshot_date'], float(s['net_liquidation']), float(s['cash']),
                                float(s['market_value']), float(s['unrealized_pnl']),
                                float(s['realized_pnl']), s.get('bench_close'),
                                s.get('regime_state'), int(s.get('positions_count') or 0),
                            ),
                        )
            conn.execute('COMMIT')
            return True
        except Exception:
            conn.execute('ROLLBACK')
            raise

    # ── 组合 CRUD ────────────────────────────────────────────

    def _hydrate_portfolio(self, row: sqlite3.Row | dict) -> dict[str, Any]:
        d = dict(row)
        d['is_primary'] = bool(d.get('is_primary'))
        d['params'] = json.loads(d.get('params_json') or '{}')
        d['plugins'] = json.loads(d.get('plugins_json') or '{}')
        d['bullet_state'] = json.loads(d.get('bullet_state_json') or '{}')
        return d

    def list_portfolios(self, market: str | None = None, include_archived: bool = True) -> list[dict[str, Any]]:
        conn = self.connect()
        clauses: list[str] = []
        args: list[Any] = []
        if market:
            clauses.append('market = ?')
            args.append(market)
        if not include_archived:
            clauses.append("status != 'archived'")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        with self._lock:
            rows = conn.execute(
                f'SELECT * FROM lab_portfolios {where} ORDER BY is_primary DESC, id ASC',
                tuple(args),
            ).fetchall()
            return [self._hydrate_portfolio(r) for r in rows]

    def get_portfolio(self, portfolio_id: int) -> dict[str, Any] | None:
        conn = self.connect()
        with self._lock:
            row = conn.execute('SELECT * FROM lab_portfolios WHERE id = ?', (int(portfolio_id),)).fetchone()
            return self._hydrate_portfolio(row) if row is not None else None

    def get_primary_portfolio(self, market: str) -> dict[str, Any] | None:
        conn = self.connect()
        with self._lock:
            row = conn.execute(
                'SELECT * FROM lab_portfolios WHERE market = ? AND is_primary = 1 ORDER BY id ASC LIMIT 1',
                (market,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM lab_portfolios WHERE market = ? AND status != 'archived' ORDER BY id ASC LIMIT 1",
                    (market,),
                ).fetchone()
            return self._hydrate_portfolio(row) if row is not None else None

    def create_portfolio(
        self,
        *,
        name: str,
        market: str,
        strategy_id: str,
        universe: str,
        initial_cash: float,
        cash: float,
        bullet_cash: float,
        bullet_state: dict[str, Any],
        params: dict[str, Any],
        plugins: dict[str, Any],
        start_date: str,
        forward_start_date: str,
        is_primary: bool = False,
        status: str = 'running',
    ) -> dict[str, Any]:
        conn = self.connect()
        now = _now_cst()
        with self._lock:
            conn.execute('BEGIN')
            try:
                if is_primary:
                    conn.execute('UPDATE lab_portfolios SET is_primary = 0 WHERE market = ?', (market,))
                else:
                    existing_primary = conn.execute(
                        'SELECT 1 FROM lab_portfolios WHERE market = ? AND is_primary = 1 LIMIT 1',
                        (market,),
                    ).fetchone()
                    if existing_primary is None:
                        is_primary = True
                cur = conn.execute(
                    """
                    INSERT INTO lab_portfolios (
                        name, market, strategy_id, status, is_primary, universe,
                        initial_cash, cash, bullet_cash, bullet_state_json,
                        params_json, plugins_json, start_date, forward_start_date,
                        last_run_date, eval_day_counter, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)
                    """,
                    (
                        name,
                        market,
                        strategy_id,
                        status,
                        1 if is_primary else 0,
                        universe,
                        float(initial_cash),
                        float(cash),
                        float(bullet_cash),
                        json.dumps(bullet_state, ensure_ascii=False),
                        json.dumps(params, ensure_ascii=False),
                        json.dumps(plugins, ensure_ascii=False),
                        start_date,
                        forward_start_date,
                        now,
                        now,
                    ),
                )
                pid = int(cur.lastrowid)
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise
            row = conn.execute('SELECT * FROM lab_portfolios WHERE id = ?', (pid,)).fetchone()
            return self._hydrate_portfolio(row)

    def update_portfolio_state(
        self,
        portfolio_id: int,
        *,
        cash: float,
        bullet_cash: float,
        bullet_state: BulletState,
        last_run_date: str | None,
        eval_day_counter: int,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                UPDATE lab_portfolios
                   SET cash = ?,
                       bullet_cash = ?,
                       bullet_state_json = ?,
                       last_run_date = ?,
                       eval_day_counter = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    round(float(cash), 4),
                    round(float(bullet_cash), 4),
                    json.dumps(bullet_state.to_dict(), ensure_ascii=False),
                    last_run_date,
                    int(eval_day_counter),
                    _now_cst(),
                    int(portfolio_id),
                ),
            )

    def update_status(self, portfolio_id: int, status: str) -> dict[str, Any]:
        if status not in ('running', 'paused', 'archived'):
            raise ValueError(f'无效组合状态: {status}')
        conn = self.connect()
        with self._lock:
            p = self.get_portfolio(portfolio_id)
            if p is None:
                raise ValueError(f'组合不存在: {portfolio_id}')
            if p['status'] == 'archived' and status != 'archived':
                raise ValueError('已归档组合只读，不可恢复运行；请使用「克隆新建」')
            conn.execute(
                'UPDATE lab_portfolios SET status = ?, updated_at = ? WHERE id = ?',
                (status, _now_cst(), int(portfolio_id)),
            )
            return self.get_portfolio(portfolio_id)  # type: ignore[return-value]

    def set_primary(self, portfolio_id: int) -> dict[str, Any]:
        conn = self.connect()
        with self._lock:
            p = self.get_portfolio(portfolio_id)
            if p is None:
                raise ValueError(f'组合不存在: {portfolio_id}')
            if p['status'] == 'archived':
                raise ValueError('已归档组合不能设为主组合')
            conn.execute('BEGIN')
            try:
                conn.execute('UPDATE lab_portfolios SET is_primary = 0 WHERE market = ?', (p['market'],))
                conn.execute(
                    'UPDATE lab_portfolios SET is_primary = 1, updated_at = ? WHERE id = ?',
                    (_now_cst(), int(portfolio_id)),
                )
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise
            return self.get_portfolio(portfolio_id)  # type: ignore[return-value]

    def delete_portfolio(self, portfolio_id: int) -> None:
        conn = self.connect()
        with self._lock:
            p = self.get_portfolio(portfolio_id)
            if p is None:
                raise ValueError(f'组合不存在: {portfolio_id}')
            if p['status'] != 'archived':
                raise ValueError('仅允许删除已归档（archived）的组合，请先归档后再删')
            if p['is_primary']:
                raise ValueError('当前市场主组合不可删除，请先将其他组合设为主组合后再删')
            conn.execute('BEGIN')
            try:
                conn.execute('DELETE FROM lab_positions WHERE portfolio_id = ?', (int(portfolio_id),))
                conn.execute('DELETE FROM lab_trades WHERE portfolio_id = ?', (int(portfolio_id),))
                conn.execute('DELETE FROM lab_snapshots WHERE portfolio_id = ?', (int(portfolio_id),))
                conn.execute('DELETE FROM lab_portfolios WHERE id = ?', (int(portfolio_id),))
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise

    # ── 持仓 / 成交 / 快照操作 ──────────────────────────────────

    def get_positions(self, portfolio_id: int) -> list[dict[str, Any]]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                'SELECT * FROM lab_positions WHERE portfolio_id = ? ORDER BY sleeve ASC, entry_date ASC, symbol ASC',
                (int(portfolio_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def replace_positions(self, portfolio_id: int, positions: dict[tuple[str, str], PositionState]) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute('BEGIN')
            try:
                conn.execute('DELETE FROM lab_positions WHERE portfolio_id = ?', (int(portfolio_id),))
                for (_, _), pos in positions.items():
                    conn.execute(
                        """
                        INSERT INTO lab_positions (
                            portfolio_id, symbol, sleeve, name, shares, avg_cost, buy_commission,
                            entry_date, peak_price, last_close, atr_at_entry, pool_name,
                            sector, industry, pending_exit_reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(portfolio_id),
                            pos.symbol,
                            pos.sleeve,
                            pos.name or pos.symbol,
                            int(pos.shares),
                            float(pos.avg_cost),
                            float(pos.buy_commission),
                            pos.entry_date,
                            float(pos.peak_price),
                            float(pos.last_close),
                            pos.atr_at_entry,
                            pos.pool_name,
                            pos.sector,
                            pos.industry,
                            pos.pending_exit_reason,
                        ),
                    )
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise

    def record_day_outputs(
        self,
        portfolio_id: int,
        *,
        fills: list[TradeFill],
        snapshots: list[DailySnapshot],
        positions: dict[tuple[str, str], PositionState],
        cash: float,
        bullet_state: BulletState,
        last_run_date: str | None,
        eval_day_counter: int,
        forward_start_date: str,
    ) -> None:
        """单事务原子落盘多日推进的成交、快照、持仓与账户余额。"""
        conn = self.connect()
        now = _now_cst()
        with self._lock:
            conn.execute('BEGIN')
            try:
                for f in fills:
                    is_wu = 1 if f.trade_date < forward_start_date else 0
                    conn.execute(
                        """
                        INSERT INTO lab_trades (
                            portfolio_id, trade_date, symbol, name, sleeve, action,
                            shares, price, commission, pnl, ret, reason, pool_name,
                            is_warmup, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(portfolio_id), f.trade_date, f.symbol, f.name or f.symbol,
                            f.sleeve, f.action, int(f.shares), float(f.price), float(f.commission),
                            f.pnl, f.ret, f.reason, f.pool_name, is_wu, now,
                        ),
                    )
                for s in snapshots:
                    is_wu = 1 if s.snapshot_date < forward_start_date else 0
                    conn.execute(
                        """
                        INSERT INTO lab_snapshots (
                            portfolio_id, snapshot_date, net_liquidation, cash, market_value,
                            bullet_cash, bullet_market_value, unrealized_pnl, realized_pnl,
                            bullet_realized_pnl, bench_close, regime_state, positions_count, is_warmup
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(portfolio_id, snapshot_date) DO UPDATE SET
                            net_liquidation = excluded.net_liquidation,
                            cash = excluded.cash,
                            market_value = excluded.market_value,
                            bullet_cash = excluded.bullet_cash,
                            bullet_market_value = excluded.bullet_market_value,
                            unrealized_pnl = excluded.unrealized_pnl,
                            realized_pnl = excluded.realized_pnl,
                            bullet_realized_pnl = excluded.bullet_realized_pnl,
                            bench_close = excluded.bench_close,
                            regime_state = excluded.regime_state,
                            positions_count = excluded.positions_count,
                            is_warmup = excluded.is_warmup
                        """,
                        (
                            int(portfolio_id), s.snapshot_date, s.net_liquidation, s.cash,
                            s.market_value, s.bullet_cash, s.bullet_market_value,
                            s.unrealized_pnl, s.realized_pnl, s.bullet_realized_pnl,
                            s.bench_close, s.regime_state, int(s.positions_count), is_wu,
                        ),
                    )
                conn.execute('DELETE FROM lab_positions WHERE portfolio_id = ?', (int(portfolio_id),))
                for (_, _), pos in positions.items():
                    conn.execute(
                        """
                        INSERT INTO lab_positions (
                            portfolio_id, symbol, sleeve, name, shares, avg_cost, buy_commission,
                            entry_date, peak_price, last_close, atr_at_entry, pool_name,
                            sector, industry, pending_exit_reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(portfolio_id), pos.symbol, pos.sleeve, pos.name or pos.symbol,
                            int(pos.shares), float(pos.avg_cost), float(pos.buy_commission),
                            pos.entry_date, float(pos.peak_price), float(pos.last_close),
                            pos.atr_at_entry, pos.pool_name, pos.sector, pos.industry,
                            pos.pending_exit_reason,
                        ),
                    )
                conn.execute(
                    """
                    UPDATE lab_portfolios
                       SET cash = ?,
                           bullet_cash = ?,
                           bullet_state_json = ?,
                           last_run_date = ?,
                           eval_day_counter = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (
                        round(float(cash), 4),
                        round(float(bullet_state.cash), 4),
                        json.dumps(bullet_state.to_dict(), ensure_ascii=False),
                        last_run_date,
                        int(eval_day_counter),
                        now,
                        int(portfolio_id),
                    ),
                )
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise

    def get_trades(
        self,
        portfolio_id: int,
        *,
        sleeve: str | None = None,
        is_warmup: int | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        conn = self.connect()
        clauses = ['portfolio_id = ?']
        args: list[Any] = [int(portfolio_id)]
        if sleeve:
            clauses.append('sleeve = ?')
            args.append(sleeve)
        if is_warmup is not None:
            clauses.append('is_warmup = ?')
            args.append(int(is_warmup))
        args.append(int(limit))
        with self._lock:
            rows = conn.execute(
                f"SELECT * FROM lab_trades WHERE {' AND '.join(clauses)} ORDER BY trade_date DESC, id DESC LIMIT ?",
                tuple(args),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_snapshots(self, portfolio_id: int, limit: int = 1000) -> list[dict[str, Any]]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM lab_snapshots
                     WHERE portfolio_id = ?
                     ORDER BY snapshot_date DESC
                     LIMIT ?
                ) sub
                ORDER BY snapshot_date ASC
                """,
                (int(portfolio_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_closed_stats(self, portfolio_id: int, *, is_warmup: int | None = None) -> dict[str, Any]:
        conn = self.connect()
        clauses = ["portfolio_id = ?", "action = 'SELL'"]
        args: list[Any] = [int(portfolio_id)]
        if is_warmup is not None:
            clauses.append('is_warmup = ?')
            args.append(int(is_warmup))
        where = ' AND '.join(clauses)
        with self._lock:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS total_closed,
                       SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
                       COALESCE(SUM(pnl), 0.0) AS realized_pnl,
                       COALESCE(SUM(CASE WHEN sleeve = 'bullet' THEN pnl ELSE 0.0 END), 0.0) AS bullet_realized_pnl
                  FROM lab_trades
                 WHERE {where}
                """,
                tuple(args),
            ).fetchone()
            total = int(row['total_closed'] or 0)
            wins = int(row['wins'] or 0)
            return {
                'total_closed': total,
                'wins': wins,
                'win_rate': round(wins / total, 4) if total > 0 else 0.0,
                'realized_pnl': round(float(row['realized_pnl'] or 0.0), 2),
                'bullet_realized_pnl': round(float(row['bullet_realized_pnl'] or 0.0), 2),
            }
