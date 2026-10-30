"""MongoDB persistence for alert records."""

import json
import math
import os
import threading
import time
from collections import defaultdict, deque
from typing import Optional

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError

DEFAULT_MONGODB_URI = "mongodb://localhost:27017/alert_system"
_client: MongoClient | None = None
_database: Database | None = None
_rate_limit_hits: dict[str, deque[float]] = defaultdict(deque)
_claimed_nonces: dict[tuple[str, str], float] = {}
_security_lock = threading.Lock()
_alert_create_lock = threading.Lock()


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
        alerts.create_index(
            [("idempotency_key", ASCENDING)],
            unique=True,
            sparse=True,
            name="api_alert_idempotency_unique",
        )
        database["hospitals"].create_index(
            [("location", "2dsphere")],
            name="location_2dsphere",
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


def hit_rate_limit(bucket: str, limit: int, window_seconds: int) -> int:
    """Record a request and return the retry delay, or zero when it is allowed."""
    now = time.monotonic()
    cutoff = now - window_seconds
    with _security_lock:
        for existing_bucket, hits in list(_rate_limit_hits.items()):
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                _rate_limit_hits.pop(existing_bucket, None)

        hits = _rate_limit_hits[bucket]
        if len(hits) >= limit:
            return max(1, math.ceil(hits[0] + window_seconds - now))
        hits.append(now)
        return 0


def claim_nonce(key_id: str, nonce: str, expires_at: float) -> bool:
    """Claim a nonce once until its expiry time."""
    now = time.time()
    with _security_lock:
        for claimed, expiry in list(_claimed_nonces.items()):
            if expiry <= now:
                _claimed_nonces.pop(claimed, None)
        claim = (key_id, nonce)
        if claim in _claimed_nonces:
            return False
        _claimed_nonces[claim] = expires_at
        return True


def find_recent_alert_by_device(device_id: str, window_seconds: int) -> Optional[dict]:
    document = _alerts().find_one(
        {
            "data.device_id": device_id,
            "received_at": {"$gte": time.time() - window_seconds},
        },
        sort=[("received_at", DESCENDING)],
    )
    return row_to_alert(document) if document else None


def find_alert_by_idempotency_key(idempotency_key: str) -> Optional[dict]:
    document = _alerts().find_one({"idempotency_key": idempotency_key})
    return row_to_alert(document) if document else None


def _insert_alert(
    alert_id: str,
    received_at: float,
    data_json: str,
    analysis: dict,
    idempotency_key: str | None,
) -> dict:
    document = {
        "id": alert_id,
        "received_at": received_at,
        "status": "received",
        "data": json.loads(data_json),
        "analysis": analysis,
    }
    if idempotency_key is not None:
        document["idempotency_key"] = idempotency_key
    _alerts().insert_one(document)
    return row_to_alert(document)


def create_alert(
    alert_id: str,
    received_at: float,
    data_json: str,
    analysis: dict,
    idempotency_key: str | None,
    deduplication_window_seconds: int = 30,
) -> tuple[str, dict]:
    """Atomically check and create an alert within this single-process MVP."""
    data = json.loads(data_json)
    with _alert_create_lock:
        if idempotency_key is not None:
            existing = find_alert_by_idempotency_key(idempotency_key)
            if existing:
                result = "idempotent" if existing["data"] == data else "idempotency_conflict"
                return result, existing

        recent = find_recent_alert_by_device(data["device_id"], deduplication_window_seconds)
        if recent:
            return "duplicate_device", recent

        try:
            alert = _insert_alert(alert_id, received_at, data_json, analysis, idempotency_key)
        except DuplicateKeyError:
            if idempotency_key is None:
                raise
            existing = find_alert_by_idempotency_key(idempotency_key)
            if existing is None:
                raise
            result = "idempotent" if existing["data"] == data else "idempotency_conflict"
            return result, existing
        return "created", alert


def find_nearest_hospitals(
    lng: float,
    lat: float,
    max_distance_m: int = 50_000,
    limit: int = 3,
) -> list[dict]:
    documents = _database["hospitals"].aggregate(
        [
            {
                "$geoNear": {
                    "near": {"type": "Point", "coordinates": [lng, lat]},
                    "distanceField": "distance_m",
                    "maxDistance": max_distance_m,
                    "spherical": True,
                    "query": {"verification_status": "verified"},
                }
            },
            {"$limit": limit},
        ]
    )
    results = []
    for hospital in documents:
        distance_km = hospital["distance_m"] / 1000
        results.append(
            {
                "name": hospital["name"],
                "lat": hospital["location"]["coordinates"][1],
                "lng": hospital["location"]["coordinates"][0],
                "distance_km": round(distance_km, 2),
                "eta_min": max(1, round(distance_km * 2)),
                "capabilities": hospital["capabilities"],
                "why": "Nearest verified hospital by straight-line distance; road routing is unavailable.",
                "verification_status": hospital["verification_status"],
            }
        )
    return results


def list_hospitals() -> list[dict]:
    """Return all seeded hospitals for display, including unverified records."""
    documents = _database["hospitals"].find(
        {},
        {"name": 1, "location": 1, "capabilities": 1, "verification_status": 1},
    ).sort("name", ASCENDING)
    return [
        {
            "name": hospital["name"],
            "lat": hospital["location"]["coordinates"][1],
            "lng": hospital["location"]["coordinates"][0],
            "capabilities": hospital["capabilities"],
            "verification_status": hospital["verification_status"],
        }
        for hospital in documents
    ]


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
