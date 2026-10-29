"""SQLite persistence for alerts."""

import json
import os
import sqlite3
from contextlib import closing
from typing import Optional

DB_PATH = os.environ.get("SOLVEX_DB", "alerts.db")


def db_connect():
    return closing(sqlite3.connect(DB_PATH))


def init_db() -> None:
    with db_connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS alerts (
                 id TEXT PRIMARY KEY,
                 received_at REAL NOT NULL,
                 status TEXT NOT NULL,
                 data TEXT NOT NULL,
                 analysis TEXT NOT NULL
               )"""
        )
        db.commit()


def insert_alert(alert_id: str, received_at: float, data_json: str) -> None:
    with db_connect() as db:
        db.execute(
            "INSERT INTO alerts (id, received_at, status, data, analysis) VALUES (?,?,?,?,?)",
            (alert_id, received_at, "received", data_json, "{}"),
        )
        db.commit()


def set_status(alert_id: str, status: str) -> None:
    with db_connect() as db:
        db.execute("UPDATE alerts SET status=? WHERE id=?", (status, alert_id))
        db.commit()


def set_alert_data(alert_id: str, data: dict) -> None:
    with db_connect() as db:
        db.execute(
            "UPDATE alerts SET data=? WHERE id=?",
            (json.dumps(data), alert_id),
        )
        db.commit()


def row_to_alert(row) -> dict:
    return {
        "id": row[0],
        "received_at": row[1],
        "status": row[2],
        "data": json.loads(row[3]),
        "analysis": json.loads(row[4]),
    }


def get_alert(alert_id: str) -> Optional[dict]:
    with db_connect() as db:
        row = db.execute(
            "SELECT id, received_at, status, data, analysis FROM alerts WHERE id=?",
            (alert_id,),
        ).fetchone()
    return row_to_alert(row) if row else None


def list_alerts() -> list[dict]:
    with db_connect() as db:
        rows = db.execute(
            "SELECT id, received_at, status, data, analysis FROM alerts ORDER BY received_at DESC"
        ).fetchall()
    return [row_to_alert(row) for row in rows]
