"""MongoDB persistence for alert records."""

import json
import os
from typing import Optional

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import PyMongoError

DEFAULT_MONGODB_URI = "mongodb://localhost:27017/alert_system"
_client: MongoClient | None = None
_database: Database | None = None


def init_db() -> None:
    """Connect to MongoDB, verify readiness, and create the API indexes."""
    global _client, _database
    if _client is not None:
        _client.admin.command("ping")
        return

    uri = os.environ.get("SOLVEX_MONGODB_URI", DEFAULT_MONGODB_URI)
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
    try:
        client.admin.command("ping")
        database = client.get_default_database()
        alerts = database["alerts"]
        alerts.create_index([("id", ASCENDING)], unique=True, name="api_alert_id_unique")
        alerts.create_index(
            [("status", ASCENDING), ("received_at", DESCENDING)],
            name="api_alert_status_received",
        )
        alerts.create_index(
            [("data.device_id", ASCENDING), ("received_at", DESCENDING)],
            name="api_alert_device_received",
        )
    except PyMongoError:
        client.close()
        raise

    _client = client
    _database = database


def close_db() -> None:
    global _client, _database
    if _client is not None:
        _client.close()
    _client = None
    _database = None


def _alerts():
    if _database is None:
        raise RuntimeError("MongoDB storage is not initialized; call init_db() during startup")
    return _database["alerts"]


def database_ready() -> bool:
    try:
        if _client is None:
            return False
        _client.admin.command("ping")
    except PyMongoError:
        return False
    return True


def insert_alert(alert_id: str, received_at: float, data_json: str, analysis: dict) -> dict:
    document = {
        "id": alert_id,
        "received_at": received_at,
        "status": "received",
        "data": json.loads(data_json),
        "analysis": analysis,
    }
    _alerts().insert_one(document)
    return row_to_alert(document)


def transition_status(
    alert_id: str,
    status: str,
    allowed_next: dict[str, set[str]],
) -> tuple[Optional[dict], Optional[str]]:
    allowed_current = [current for current, next_statuses in allowed_next.items() if status in next_statuses]
    updated = _alerts().find_one_and_update(
        {"id": alert_id, "status": {"$in": allowed_current}},
        {"$set": {"status": status}},
        return_document=ReturnDocument.AFTER,
    )
    if updated:
        return row_to_alert(updated), None
    existing = _alerts().find_one({"id": alert_id}, {"status": 1})
    return (None, existing["status"]) if existing else (None, None)


def merge_alert_data(alert_id: str, changes: dict, analysis: dict) -> Optional[dict]:
    fields = {f"data.{key}": value for key, value in changes.items()}
    updated = _alerts().find_one_and_update(
        {"id": alert_id},
        {"$set": {**fields, "analysis": analysis}},
        return_document=ReturnDocument.AFTER,
    )
    return row_to_alert(updated) if updated else None


def set_analysis(alert_id: str, analysis: dict) -> bool:
    result = _alerts().update_one({"id": alert_id}, {"$set": {"analysis": analysis}})
    return result.matched_count == 1


def row_to_alert(document: dict) -> dict:
    return {
        "id": document["id"],
        "received_at": document["received_at"],
        "status": document["status"],
        "data": document["data"],
        "analysis": document.get("analysis", {}),
    }


def get_alert(alert_id: str) -> Optional[dict]:
    document = _alerts().find_one({"id": alert_id})
    return row_to_alert(document) if document else None


def list_alerts() -> list[dict]:
    documents = _alerts().find().sort("received_at", DESCENDING)
    return [row_to_alert(document) for document in documents]
