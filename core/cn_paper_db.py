"""A 股本地模拟盘 SQLite 持久化层（独立 cn_paper_* 四表，不触碰美股 paper_* 表）。"""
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


class CNPaperDatabase:
    """管理 A 股本地模拟盘账户、持仓、成交与每日净值快照。"""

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
            CREATE TABLE IF NOT EXISTS cn_paper_account (
                id                 INTEGER PRIMARY KEY CHECK(id = 1),
                board              TEXT NOT NULL DEFAULT 'main',
                strategy           TEXT NOT NULL DEFAULT 'cn_rs_momentum',
                initial_cash       REAL NOT NULL DEFAULT 50000.0,
                cash               REAL NOT NULL DEFAULT 50000.0,
                max_positions      INTEGER NOT NULL DEFAULT 4,
                position_pct       REAL NOT NULL DEFAULT 0.25,
                rebalance_days     INTEGER NOT NULL DEFAULT 10,
                rotation_top_n     INTEGER NOT NULL DEFAULT 4,
                regime_enabled     INTEGER NOT NULL DEFAULT 1,
                force_flat_in_bear INTEGER NOT NULL DEFAULT 0,
                start_date         TEXT NOT NULL,
                last_run_date      TEXT,
                eval_day_counter   INTEGER NOT NULL DEFAULT 0,
                created_at         TEXT NOT NULL,
                updated_at         TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cn_paper_positions (
                symbol              TEXT PRIMARY KEY,
                name                TEXT NOT NULL,
                shares              INTEGER NOT NULL,
                avg_cost            REAL NOT NULL,
                buy_commission      REAL NOT NULL DEFAULT 0.0,
                entry_date          TEXT NOT NULL,
                peak_price          REAL NOT NULL,
                atr_at_entry        REAL,
                pending_exit_reason TEXT
            );

            CREATE TABLE IF NOT EXISTS cn_paper_trades (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date  TEXT NOT NULL,
                symbol      TEXT NOT NULL,
                name        TEXT NOT NULL,
                action      TEXT NOT NULL,
                shares      INTEGER NOT NULL,
                price       REAL NOT NULL,
                commission  REAL NOT NULL DEFAULT 0.0,
                pnl         REAL,
                ret         REAL,
                reason      TEXT,
                created_at  TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cn_paper_trades_date
                ON cn_paper_trades(trade_date DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_cn_paper_trades_sym
                ON cn_paper_trades(symbol, id DESC);

            CREATE TABLE IF NOT EXISTS cn_paper_snapshots (
                snapshot_date   TEXT PRIMARY KEY,
                net_liquidation REAL NOT NULL,
                cash            REAL NOT NULL,
                market_value    REAL NOT NULL,
                unrealized_pnl  REAL NOT NULL,
                realized_pnl    REAL NOT NULL,
                bench_close     REAL,
                regime_state    TEXT,
                positions_count INTEGER NOT NULL DEFAULT 0
            );
        """)

    # ── 账户操作 ────────────────────────────────────────────

    def ensure_account(
        self,
        board: str = 'main',
        strategy: str = 'cn_rs_momentum',
        initial_cash: float = 50000.0,
        max_positions: int = 4,
        position_pct: float = 0.25,
        rebalance_days: int = 10,
        rotation_top_n: int = 4,
        regime_enabled: bool = True,
        force_flat_in_bear: bool = False,
        start_date: str | None = None,
    ) -> dict:
        conn = self.connect()
        with self._lock:
            row = conn.execute('SELECT * FROM cn_paper_account WHERE id = 1').fetchone()
            if row is not None:
                return dict(row)
            now = _now_cst()
            sdate = start_date or datetime.now(_CST).date().strftime('%Y-%m-%d')
            conn.execute(
                """
                INSERT INTO cn_paper_account (
                    id, board, strategy, initial_cash, cash,
                    max_positions, position_pct, rebalance_days, rotation_top_n,
                    regime_enabled, force_flat_in_bear, start_date, last_run_date,
                    eval_day_counter, created_at, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)
                """,
                (
                    board, strategy, float(initial_cash), float(initial_cash),
                    int(max_positions), float(position_pct),
                    int(rebalance_days), int(rotation_top_n),
                    1 if regime_enabled else 0,
                    1 if force_flat_in_bear else 0,
                    sdate, now, now,
                ),
            )
            row = conn.execute('SELECT * FROM cn_paper_account WHERE id = 1').fetchone()
            return dict(row)

    def get_account(self) -> dict | None:
        conn = self.connect()
        with self._lock:
            row = conn.execute('SELECT * FROM cn_paper_account WHERE id = 1').fetchone()
            return dict(row) if row is not None else None

    def reset_account(
        self,
        board: str = 'main',
        strategy: str = 'cn_rs_momentum',
        initial_cash: float = 50000.0,
        max_positions: int = 4,
        position_pct: float = 0.25,
        rebalance_days: int = 10,
        rotation_top_n: int = 4,
        regime_enabled: bool = True,
        force_flat_in_bear: bool = False,
        start_date: str | None = None,
    ) -> dict:
        conn = self.connect()
        now = _now_cst()
        sdate = start_date or datetime.now(_CST).date().strftime('%Y-%m-%d')
        with self._lock:
            conn.execute('BEGIN')
            try:
                conn.execute('DELETE FROM cn_paper_positions')
                conn.execute('DELETE FROM cn_paper_trades')
                conn.execute('DELETE FROM cn_paper_snapshots')
                conn.execute('DELETE FROM cn_paper_account WHERE id = 1')
                conn.execute(
                    """
                    INSERT INTO cn_paper_account (
                        id, board, strategy, initial_cash, cash,
                        max_positions, position_pct, rebalance_days, rotation_top_n,
                        regime_enabled, force_flat_in_bear, start_date, last_run_date,
                        eval_day_counter, created_at, updated_at
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?)
                    """,
                    (
                        board, strategy, float(initial_cash), float(initial_cash),
                        int(max_positions), float(position_pct),
                        int(rebalance_days), int(rotation_top_n),
                        1 if regime_enabled else 0,
                        1 if force_flat_in_bear else 0,
                        sdate, now, now,
                    ),
                )
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise
            row = conn.execute('SELECT * FROM cn_paper_account WHERE id = 1').fetchone()
            return dict(row)

    def update_account_state(
        self,
        cash: float,
        last_run_date: str | None,
        eval_day_counter: int | None = None,
    ) -> None:
        conn = self.connect()
        with self._lock:
            if eval_day_counter is not None:
                conn.execute(
                    'UPDATE cn_paper_account SET cash = ?, last_run_date = ?, eval_day_counter = ?, updated_at = ? WHERE id = 1',
                    (float(cash), last_run_date, int(eval_day_counter), _now_cst()),
                )
            else:
                conn.execute(
                    'UPDATE cn_paper_account SET cash = ?, last_run_date = ?, updated_at = ? WHERE id = 1',
                    (float(cash), last_run_date, _now_cst()),
                )

    # ── 持仓操作 ────────────────────────────────────────────

    def get_positions(self) -> list[dict]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                'SELECT * FROM cn_paper_positions ORDER BY entry_date ASC, symbol ASC'
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_position(
        self,
        symbol: str,
        name: str,
        shares: int,
        avg_cost: float,
        entry_date: str,
        peak_price: float,
        buy_commission: float = 0.0,
        atr_at_entry: float | None = None,
        pending_exit_reason: str | None = None,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO cn_paper_positions (
                    symbol, name, shares, avg_cost, buy_commission,
                    entry_date, peak_price, atr_at_entry, pending_exit_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    name = excluded.name,
                    shares = excluded.shares,
                    avg_cost = excluded.avg_cost,
                    buy_commission = excluded.buy_commission,
                    entry_date = excluded.entry_date,
                    peak_price = excluded.peak_price,
                    atr_at_entry = excluded.atr_at_entry,
                    pending_exit_reason = excluded.pending_exit_reason
                """,
                (
                    symbol.strip(), str(name or symbol), int(shares),
                    float(avg_cost), float(buy_commission),
                    entry_date, float(peak_price),
                    float(atr_at_entry) if atr_at_entry is not None else None,
                    pending_exit_reason,
                ),
            )

    def delete_position(self, symbol: str) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute('DELETE FROM cn_paper_positions WHERE symbol = ?', (symbol.strip(),))

    # ── 成交记录 ────────────────────────────────────────────

    def add_trade(
        self,
        trade_date: str,
        symbol: str,
        name: str,
        action: str,
        shares: int,
        price: float,
        commission: float = 0.0,
        pnl: float | None = None,
        ret: float | None = None,
        reason: str | None = None,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO cn_paper_trades (
                    trade_date, symbol, name, action, shares, price,
                    commission, pnl, ret, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_date, symbol.strip(), str(name or symbol), action.upper(),
                    int(shares), float(price), float(commission),
                    float(pnl) if pnl is not None else None,
                    float(ret) if ret is not None else None,
                    reason, _now_cst(),
                ),
            )

    def get_trades(self, symbol: str | None = None, limit: int = 200) -> list[dict]:
        conn = self.connect()
        with self._lock:
            if symbol:
                rows = conn.execute(
                    'SELECT * FROM cn_paper_trades WHERE symbol = ? ORDER BY trade_date DESC, id DESC LIMIT ?',
                    (symbol.strip(), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT * FROM cn_paper_trades ORDER BY trade_date DESC, id DESC LIMIT ?',
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_closed_stats(self) -> dict:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                "SELECT pnl, commission FROM cn_paper_trades WHERE action = 'SELL'"
            ).fetchall()
            comm_row = conn.execute('SELECT COALESCE(SUM(commission), 0.0) FROM cn_paper_trades').fetchone()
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
        bench_close: float | None,
        regime_state: str | None,
        positions_count: int,
    ) -> None:
        conn = self.connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO cn_paper_snapshots (
                    snapshot_date, net_liquidation, cash, market_value,
                    unrealized_pnl, realized_pnl, bench_close, regime_state, positions_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_date) DO UPDATE SET
                    net_liquidation = excluded.net_liquidation,
                    cash = excluded.cash,
                    market_value = excluded.market_value,
                    unrealized_pnl = excluded.unrealized_pnl,
                    realized_pnl = excluded.realized_pnl,
                    bench_close = excluded.bench_close,
                    regime_state = excluded.regime_state,
                    positions_count = excluded.positions_count
                """,
                (
                    snapshot_date, float(net_liquidation), float(cash), float(market_value),
                    float(unrealized_pnl), float(realized_pnl),
                    float(bench_close) if bench_close is not None else None,
                    regime_state, int(positions_count),
                ),
            )

    def get_snapshots(self, limit: int = 500) -> list[dict]:
        conn = self.connect()
        with self._lock:
            rows = conn.execute(
                'SELECT * FROM cn_paper_snapshots ORDER BY snapshot_date ASC LIMIT ?',
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]
