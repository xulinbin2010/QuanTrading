"""本地模拟盘 SQLite 持久化层（独立于原 IB orders/account_snapshots 表）。"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import config

_CST = ZoneInfo('Asia/Shanghai')


def _now_cst() -> str:
    return datetime.now(_CST).strftime('%Y-%m-%d %H:%M:%S')


class PaperDatabase:
    """管理本地模拟盘账户、持仓、成交与每日净值快照。"""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or config.DB_PATH
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute('SELECT 1')
                    return self._conn
                except Exception:
                    self._conn = None
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.isolation_level = None  # autocommit
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            self._init_schema(conn)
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

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS paper_account (
                id             INTEGER PRIMARY KEY CHECK(id = 1),
                strategy       TEXT NOT NULL DEFAULT 'rs_momentum',
                pool_mode      TEXT NOT NULL DEFAULT 'strict',
                universe       TEXT NOT NULL DEFAULT 'sp500+ndx',
                top_n          INTEGER NOT NULL DEFAULT 4,
                rebalance_days INTEGER NOT NULL DEFAULT 5,
                initial_cash   REAL NOT NULL DEFAULT 60000.0,
                cash           REAL NOT NULL DEFAULT 60000.0,
                start_date     TEXT NOT NULL,
                last_run_date  TEXT,
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_positions (
                symbol       TEXT PRIMARY KEY,
                shares       INTEGER NOT NULL,
                avg_cost     REAL NOT NULL,
                entry_date   TEXT NOT NULL,
                peak_price   REAL NOT NULL,
                atr_at_entry REAL,
                pool_name    TEXT,
                sector       TEXT,
                industry     TEXT
            );

            CREATE TABLE IF NOT EXISTS paper_trades (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date  TEXT NOT NULL,
                symbol      TEXT NOT NULL,
                action      TEXT NOT NULL,
                shares      INTEGER NOT NULL,
                price       REAL NOT NULL,
                commission  REAL NOT NULL DEFAULT 0.0,
                pnl         REAL,
                ret         REAL,
                reason      TEXT,
                pool_name   TEXT,
                created_at  TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_paper_trades_date
                ON paper_trades(trade_date DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_paper_trades_sym
                ON paper_trades(symbol, id DESC);

            CREATE TABLE IF NOT EXISTS paper_snapshots (
                snapshot_date   TEXT PRIMARY KEY,
                net_liquidation REAL NOT NULL,
                cash            REAL NOT NULL,
                market_value    REAL NOT NULL,
                unrealized_pnl  REAL NOT NULL,
                realized_pnl    REAL NOT NULL,
                spy_close       REAL,
                positions_count INTEGER NOT NULL DEFAULT 0
            );
        """)

    # ── 账户操作 ────────────────────────────────────────────

    def _normalize_legacy_account(self, conn: sqlite3.Connection, row_dict: dict) -> dict:
        """历史库若仍存有 ai_momentum / pool_mode='ai' / universe='ai'，自动平滑迁移为客观策略。"""
        updates = {}
        if row_dict.get('strategy') == 'ai_momentum':
            updates['strategy'] = 'rs_momentum'
        if row_dict.get('pool_mode') == 'ai':
            updates['pool_mode'] = 'strict'
        if (row_dict.get('universe') or '').lower() in ('', 'ai', 'sp500', 'nasdaq100', 'ndx'):
            updates['universe'] = 'sp500+ndx'
        if updates:
            updates['updated_at'] = _now_cst()
            set_clause = ', '.join(f'{k} = ?' for k in updates)
            conn.execute(f'UPDATE paper_account SET {set_clause} WHERE id = 1', tuple(updates.values()))
            conn.commit()
            row_dict.update(updates)
        return row_dict

    def ensure_account(
        self,
        strategy: str = 'rs_momentum',
        pool_mode: str = 'strict',
        universe: str = 'sp500+ndx',
        top_n: int = 4,
        rebalance_days: int = 5,
        initial_cash: float | None = None,
        start_date: str | None = None,
    ) -> dict:
        conn = self.connect()
        with self._lock:
            row = conn.execute('SELECT * FROM paper_account WHERE id = 1').fetchone()
            if row is not None:
                return self._normalize_legacy_account(conn, dict(row))
            now = _now_cst()
            init_cash = float(initial_cash if initial_cash is not None else getattr(config, 'INITIAL_CASH', 60000.0))
            sdate = start_date or datetime.now(_CST).date().strftime('%Y-%m-%d')
            conn.execute(
                """
                INSERT INTO paper_account (
                    id, strategy, pool_mode, universe, top_n, rebalance_days,
                    initial_cash, cash, start_date, last_run_date, created_at, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (strategy, pool_mode, universe, int(top_n), int(rebalance_days),
                 init_cash, init_cash, sdate, now, now),
            )
            row = conn.execute('SELECT * FROM paper_account WHERE id = 1').fetchone()
            return dict(row)

    def get_account(self) -> dict | None:
        conn = self.connect()
        with self._lock:
            row = conn.execute('SELECT * FROM paper_account WHERE id = 1').fetchone()
            return self._normalize_legacy_account(conn, dict(row)) if row is not None else None

    def reset_account(
        self,
        strategy: str = 'rs_momentum',
        pool_mode: str = 'strict',
        universe: str = 'sp500+ndx',
        top_n: int = 4,
        rebalance_days: int = 5,
        initial_cash: float = 60000.0,
        start_date: str | None = None,
    ) -> dict:
        conn = self.connect()
        now = _now_cst()
        sdate = start_date or datetime.now(_CST).date().strftime('%Y-%m-%d')
        with self._lock:
            conn.execute('BEGIN')
            try:
                conn.execute('DELETE FROM paper_positions')
                conn.execute('DELETE FROM paper_trades')
                conn.execute('DELETE FROM paper_snapshots')
                conn.execute('DELETE FROM paper_account WHERE id = 1')
                conn.execute(
                    """
                    INSERT INTO paper_account (
                        id, strategy, pool_mode, universe, top_n, rebalance_days,
                        initial_cash, cash, start_date, last_run_date, created_at, updated_at
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (strategy, pool_mode, universe, int(top_n), int(rebalance_days),
                     float(initial_cash), float(initial_cash), sdate, now, now),
                )
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise
            row = conn.execute('SELECT * FROM paper_account WHERE id = 1').fetchone()
            return dict(row)

    def update_account_state(self, cash: float, last_run_date: str | None) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                'UPDATE paper_account SET cash = ?, last_run_date = ?, updated_at = ? WHERE id = 1',
                (float(cash), last_run_date, _now_cst()),
            )

    # ── 持仓操作 ────────────────────────────────────────────

    def get_positions(self) -> list[dict]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute('SELECT * FROM paper_positions ORDER BY entry_date ASC, symbol ASC').fetchall()
            return [dict(r) for r in rows]

    def upsert_position(
        self,
        symbol: str,
        shares: int,
        avg_cost: float,
        entry_date: str,
        peak_price: float,
        atr_at_entry: float | None = None,
        pool_name: str | None = None,
        sector: str | None = None,
        industry: str | None = None,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO paper_positions (
                    symbol, shares, avg_cost, entry_date, peak_price,
                    atr_at_entry, pool_name, sector, industry
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    shares = excluded.shares,
                    avg_cost = excluded.avg_cost,
                    entry_date = excluded.entry_date,
                    peak_price = excluded.peak_price,
                    atr_at_entry = excluded.atr_at_entry,
                    pool_name = excluded.pool_name,
                    sector = excluded.sector,
                    industry = excluded.industry
                """,
                (symbol.upper(), int(shares), float(avg_cost), entry_date, float(peak_price),
                 atr_at_entry, pool_name, sector, industry),
            )

    def delete_position(self, symbol: str) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute('DELETE FROM paper_positions WHERE symbol = ?', (symbol.upper(),))

    # ── 成交记录 ────────────────────────────────────────────

    def add_trade(
        self,
        trade_date: str,
        symbol: str,
        action: str,
        shares: int,
        price: float,
        commission: float = 0.0,
        pnl: float | None = None,
        ret: float | None = None,
        reason: str | None = None,
        pool_name: str | None = None,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO paper_trades (
                    trade_date, symbol, action, shares, price, commission,
                    pnl, ret, reason, pool_name, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (trade_date, symbol.upper(), action.upper(), int(shares), float(price),
                 float(commission), pnl, ret, reason, pool_name, _now_cst()),
            )

    def get_trades(self, symbol: str | None = None, limit: int = 200) -> list[dict]:
        conn = self.connect()
        with self._lock:
            if symbol:
                rows = conn.execute(
                    'SELECT * FROM paper_trades WHERE symbol = ? ORDER BY trade_date DESC, id DESC LIMIT ?',
                    (symbol.upper(), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT * FROM paper_trades ORDER BY trade_date DESC, id DESC LIMIT ?',
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_closed_stats(self) -> dict:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                "SELECT pnl, commission FROM paper_trades WHERE action = 'SELL'"
            ).fetchall()
            comm_row = conn.execute('SELECT COALESCE(SUM(commission), 0.0) FROM paper_trades').fetchone()
        sells = [dict(r) for r in rows]
        total_trades = len(sells)
        wins = sum(1 for r in sells if (r['pnl'] or 0.0) > 0)
        realized_pnl = sum(float(r['pnl'] or 0.0) for r in sells)
        total_commission = float(comm_row[0] or 0.0) if comm_row else 0.0
        return {
            'total_trades': total_trades,
            'wins': wins,
            'win_rate': round(wins / total_trades, 4) if total_trades else 0.0,
            'realized_pnl': round(realized_pnl, 2),
            'total_commission': round(total_commission, 2),
        }

    # ── 每日净值快照 ────────────────────────────────────────

    def upsert_snapshot(
        self,
        snapshot_date: str,
        net_liquidation: float,
        cash: float,
        market_value: float,
        unrealized_pnl: float,
        realized_pnl: float,
        spy_close: float | None,
        positions_count: int,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO paper_snapshots (
                    snapshot_date, net_liquidation, cash, market_value,
                    unrealized_pnl, realized_pnl, spy_close, positions_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_date) DO UPDATE SET
                    net_liquidation = excluded.net_liquidation,
                    cash = excluded.cash,
                    market_value = excluded.market_value,
                    unrealized_pnl = excluded.unrealized_pnl,
                    realized_pnl = excluded.realized_pnl,
                    spy_close = excluded.spy_close,
                    positions_count = excluded.positions_count
                """,
                (snapshot_date, float(net_liquidation), float(cash), float(market_value),
                 float(unrealized_pnl), float(realized_pnl),
                 float(spy_close) if spy_close is not None else None,
                 int(positions_count)),
            )

    def get_snapshots(self, limit: int = 500) -> list[dict]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                'SELECT * FROM paper_snapshots ORDER BY snapshot_date ASC LIMIT ?',
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]
