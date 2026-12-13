import json
import sqlite3
import time
from typing import Any, Dict, List, Optional


class LabDatabase:
    """Zero-budget SQLite persistence for 1,000 strategy arms, trades, debates, and equity history."""

    def __init__(self, db_path: str = "lab_state.db") -> None:
        self.db_path = db_path
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS arms (
                    arm_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    archetype TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PROBATION',
                    shadow_wins INTEGER NOT NULL DEFAULT 0,
                    shadow_losses INTEGER NOT NULL DEFAULT 0,
                    shadow_gross_profit REAL NOT NULL DEFAULT 0.0,
                    shadow_gross_loss REAL NOT NULL DEFAULT 0.0,
                    live_wins INTEGER NOT NULL DEFAULT 0,
                    live_losses INTEGER NOT NULL DEFAULT 0,
                    live_pnl REAL NOT NULL DEFAULT 0.0,
                    recent_outcomes_json TEXT NOT NULL DEFAULT '[]',
                    alpha REAL NOT NULL DEFAULT 1.0,
                    beta REAL NOT NULL DEFAULT 1.0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trades (
                    trade_id TEXT PRIMARY KEY,
                    arm_id TEXT NOT NULL,
                    mode TEXT NOT NULL, -- SHADOW or LIVE
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL, -- BUY or SELL
                    lot REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    sl_price REAL NOT NULL,
                    tp_price REAL NOT NULL,
                    exit_price REAL,
                    pnl_usd REAL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'OPEN', -- OPEN or CLOSED
                    open_consensus REAL NOT NULL DEFAULT 0.0,
                    close_reason TEXT DEFAULT '',
                    opened_at REAL NOT NULL,
                    closed_at REAL
                );

                CREATE TABLE IF NOT EXISTS debates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    phase TEXT NOT NULL, -- PRE_OPEN or PRE_CLOSE
                    arm_id TEXT NOT NULL,
                    proposed_action TEXT NOT NULL,
                    consensus_score REAL NOT NULL,
                    approved INTEGER NOT NULL,
                    transcript_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS equity_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    balance REAL NOT NULL,
                    equity REAL NOT NULL,
                    daily_pnl REAL NOT NULL,
                    live_arms INTEGER NOT NULL,
                    probation_arms INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    def upsert_arms_bulk(self, arms_rows: List[Dict[str, Any]]) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO arms (
                    arm_id, symbol, archetype, timeframe, params_json, status,
                    shadow_wins, shadow_losses, shadow_gross_profit, shadow_gross_loss,
                    live_wins, live_losses, live_pnl, recent_outcomes_json, alpha, beta, updated_at
                ) VALUES (
                    :arm_id, :symbol, :archetype, :timeframe, :params_json, :status,
                    :shadow_wins, :shadow_losses, :shadow_gross_profit, :shadow_gross_loss,
                    :live_wins, :live_losses, :live_pnl, :recent_outcomes_json, :alpha, :beta, :updated_at
                )
                ON CONFLICT(arm_id) DO UPDATE SET
                    status = excluded.status,
                    shadow_wins = excluded.shadow_wins,
                    shadow_losses = excluded.shadow_losses,
                    shadow_gross_profit = excluded.shadow_gross_profit,
                    shadow_gross_loss = excluded.shadow_gross_loss,
                    live_wins = excluded.live_wins,
                    live_losses = excluded.live_losses,
                    live_pnl = excluded.live_pnl,
                    recent_outcomes_json = excluded.recent_outcomes_json,
                    alpha = excluded.alpha,
                    beta = excluded.beta,
                    updated_at = excluded.updated_at
                """,
                [{**r, "updated_at": now} for r in arms_rows],
            )

    def load_arms(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM arms").fetchall()
            return [dict(r) for r in rows]

    def log_debate(
        self,
        symbol: str,
        phase: str,
        arm_id: str,
        proposed_action: str,
        consensus_score: float,
        approved: bool,
        transcript: List[Dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO debates (
                    symbol, phase, arm_id, proposed_action, consensus_score, approved, transcript_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    phase,
                    arm_id,
                    proposed_action,
                    consensus_score,
                    1 if approved else 0,
                    json.dumps(transcript),
                    time.time(),
                ),
            )

    def get_recent_debates(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM debates ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                item["transcript"] = json.loads(item.pop("transcript_json"))
                result.append(item)
            return result

    def record_trade(self, trade: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO trades (
                    trade_id, arm_id, mode, symbol, side, lot, entry_price,
                    sl_price, tp_price, exit_price, pnl_usd, status,
                    open_consensus, close_reason, opened_at, closed_at
                ) VALUES (
                    :trade_id, :arm_id, :mode, :symbol, :side, :lot, :entry_price,
                    :sl_price, :tp_price, :exit_price, :pnl_usd, :status,
                    :open_consensus, :close_reason, :opened_at, :closed_at
                )
                """,
                trade,
            )

    def get_recent_trades(self, limit: int = 30, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if mode:
                rows = conn.execute(
                    "SELECT * FROM trades WHERE mode = ? ORDER BY opened_at DESC LIMIT ?",
                    (mode, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM trades ORDER BY opened_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def log_equity(
        self,
        balance: float,
        equity: float,
        daily_pnl: float,
        live_arms: int,
        probation_arms: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO equity_snapshots (
                    balance, equity, daily_pnl, live_arms, probation_arms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (balance, equity, daily_pnl, live_arms, probation_arms, time.time()),
            )
