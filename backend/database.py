"""SQLite persistence for analysis summaries and transaction timelines."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Optional, Sequence
from uuid import uuid4


DEFAULT_DATABASE_PATH = Path(__file__).with_name("leaklens.sqlite3")

SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis_sessions (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    transaction_count INTEGER NOT NULL,
    date_start TEXT,
    date_end TEXT,
    analytics_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES analysis_sessions(id) ON DELETE CASCADE,
    payee TEXT NOT NULL,
    subscription_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES analysis_sessions(id) ON DELETE CASCADE,
    alert_type TEXT NOT NULL,
    payee TEXT NOT NULL,
    alert_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES analysis_sessions(id) ON DELETE CASCADE,
    transaction_date TEXT NOT NULL,
    payee TEXT NOT NULL,
    amount REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_created_at
    ON analysis_sessions(created_at);
CREATE INDEX IF NOT EXISTS idx_subscriptions_session
    ON subscriptions(session_id);
CREATE INDEX IF NOT EXISTS idx_alerts_session
    ON alerts(session_id);
CREATE INDEX IF NOT EXISTS idx_transactions_session_date
    ON transactions(session_id, transaction_date);
"""


def _database_path(db_path: Optional[str | Path] = None) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DATABASE_PATH


def _connect(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    path = _database_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db(db_path: Optional[str | Path] = None) -> None:
    """Create the database file and all required tables if absent."""
    with closing(_connect(db_path)) as connection:
        connection.executescript(SCHEMA)
        connection.commit()


def save_analysis(
    analytics: Mapping[str, Any],
    subscriptions: Sequence[Mapping[str, Any]],
    alerts: Sequence[Mapping[str, Any]],
    transactions: Sequence[Mapping[str, Any]],
    db_path: Optional[str | Path] = None,
) -> dict[str, str]:
    """Persist one complete analysis without storing the uploaded file."""
    init_db(db_path)
    analysis_id = str(uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    dates = [str(transaction["date"]) for transaction in transactions]
    date_start = min(dates) if dates else None
    date_end = max(dates) if dates else None

    with closing(_connect(db_path)) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO analysis_sessions
                    (id, created_at, transaction_count, date_start, date_end, analytics_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    analysis_id,
                    created_at,
                    len(transactions),
                    date_start,
                    date_end,
                    json.dumps(dict(analytics), allow_nan=False),
                ),
            )
            connection.executemany(
                """
                INSERT INTO subscriptions (session_id, payee, subscription_json)
                VALUES (?, ?, ?)
                """,
                [
                    (
                        analysis_id,
                        str(subscription["payee"]),
                        json.dumps(dict(subscription), allow_nan=False),
                    )
                    for subscription in subscriptions
                ],
            )
            connection.executemany(
                """
                INSERT INTO alerts (session_id, alert_type, payee, alert_json)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        analysis_id,
                        str(alert["alert_type"]),
                        str(alert.get("payee") or ""),
                        json.dumps(dict(alert), allow_nan=False),
                    )
                    for alert in alerts
                ],
            )
            connection.executemany(
                """
                INSERT INTO transactions (session_id, transaction_date, payee, amount)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        analysis_id,
                        str(transaction["date"]),
                        str(transaction["payee"]),
                        float(transaction["amount"]),
                    )
                    for transaction in transactions
                ],
            )
    return {"analysis_id": analysis_id, "created_at": created_at}


def get_latest_analysis(db_path: Optional[str | Path] = None) -> Optional[dict[str, Any]]:
    """Return the most recently stored analysis summary, if one exists."""
    init_db(db_path)
    with closing(_connect(db_path)) as connection:
        row = connection.execute(
            """
            SELECT id, created_at, transaction_count, date_start, date_end, analytics_json
            FROM analysis_sessions
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """
        ).fetchone()
    if row is None:
        return None
    return {
        "analysis_id": row["id"],
        "created_at": row["created_at"],
        "transaction_count": row["transaction_count"],
        "date_start": row["date_start"],
        "date_end": row["date_end"],
        "analytics": json.loads(row["analytics_json"]),
    }


def _latest_session_id(connection: sqlite3.Connection) -> Optional[str]:
    row = connection.execute(
        "SELECT id FROM analysis_sessions ORDER BY created_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return str(row["id"]) if row else None


def get_latest_subscriptions(
    db_path: Optional[str | Path] = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with closing(_connect(db_path)) as connection:
        session_id = _latest_session_id(connection)
        if session_id is None:
            return []
        rows = connection.execute(
            """
            SELECT subscription_json FROM subscriptions
            WHERE session_id = ? ORDER BY payee, id
            """,
            (session_id,),
        ).fetchall()
    return [json.loads(row["subscription_json"]) for row in rows]


def get_latest_alerts(db_path: Optional[str | Path] = None) -> list[dict[str, Any]]:
    init_db(db_path)
    with closing(_connect(db_path)) as connection:
        session_id = _latest_session_id(connection)
        if session_id is None:
            return []
        rows = connection.execute(
            """
            SELECT alert_json FROM alerts
            WHERE session_id = ? ORDER BY id
            """,
            (session_id,),
        ).fetchall()
    return [json.loads(row["alert_json"]) for row in rows]


def get_latest_transactions(
    db_path: Optional[str | Path] = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with closing(_connect(db_path)) as connection:
        session_id = _latest_session_id(connection)
        if session_id is None:
            return []
        rows = connection.execute(
            """
            SELECT transaction_date, payee, amount FROM transactions
            WHERE session_id = ? ORDER BY transaction_date, id
            """,
            (session_id,),
        ).fetchall()
    return [
        {
            "date": row["transaction_date"],
            "payee": row["payee"],
            "amount": float(row["amount"]),
        }
        for row in rows
    ]