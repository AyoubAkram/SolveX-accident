"""MongoDB persistence for alert records."""

import hashlib
import json
import math
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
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
        users = database["users"]
        sessions = database["user_sessions"]
        hospital_alerts = database["hospital_alerts"]
        _ensure_alert_user_id_allowed(database)
        _ensure_hospital_availability_allowed(database)
        _ensure_user_health_fields_allowed(database)
        user_indexes = users.index_information()
        for obsolete_index in ("user_email_unique", "user_id_unique"):
            if obsolete_index in user_indexes:
                users.drop_index(obsolete_index)
        if not any(
            index.get("key") == [("username", ASCENDING)] and index.get("unique")
            for index in user_indexes.values()
        ):
            users.create_index(
                [("username", ASCENDING)], unique=True, name="user_username_unique"
            )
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
        sessions.create_index(
            [("token_hash", ASCENDING)], unique=True, name="user_session_token_unique"
        )
        sessions.create_index(
            [("expires_at", ASCENDING)], expireAfterSeconds=0, name="user_session_expiry"
        )
        hospital_alerts.create_index(
            [("alert_id", ASCENDING)], unique=True, name="hospital_alert_id_unique"
        )
        hospital_alerts.create_index(
            [("hospital_name", ASCENDING), ("received_at", DESCENDING)],
            name="hospital_alert_inbox",
        )
    except PyMongoError:
        client.close()
        raise

    _client = client
    _database = database


def _ensure_alert_user_id_allowed(database: Database) -> None:
    """Keep strict alert validators compatible with optional alert ownership and assignment."""
    collections = database.command("listCollections", filter={"name": "alerts"})
    entries = collections.get("cursor", {}).get("firstBatch", [])
    if not entries:
        return

    validator = entries[0].get("options", {}).get("validator", {})
    schema = validator.get("$jsonSchema")
    if not isinstance(schema, dict) or schema.get("additionalProperties") is not False:
        return
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise RuntimeError("The alerts MongoDB validator has no JSON Schema properties.")
    additions = {}
    if "user_id" not in properties:
        additions["user_id"] = {"bsonType": "string", "minLength": 1}
    if "hospital_name" not in properties:
        additions["hospital_name"] = {"bsonType": "string", "minLength": 1, "maxLength": 200}
    if not additions:
        return

    updated_schema = {**schema, "properties": {**properties, **additions}}
    database.command(
        "collMod",
        "alerts",
        validator={**validator, "$jsonSchema": updated_schema},
    )


def _ensure_hospital_availability_allowed(database: Database) -> None:
    """Keep strict hospital validators compatible with availability tracking."""
    collections = database.command("listCollections", filter={"name": "hospitals"})
    entries = collections.get("cursor", {}).get("firstBatch", [])
    if not entries:
        return

    validator = entries[0].get("options", {}).get("validator", {})
    schema = validator.get("$jsonSchema")
    if not isinstance(schema, dict) or schema.get("additionalProperties") is not False:
        return
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise RuntimeError("The hospitals MongoDB validator has no JSON Schema properties.")
    if "availability_status" in properties:
        return

    updated_schema = {
        **schema,
        "properties": {
            **properties,
            "availability_status": {
                "enum": ["available", "limited", "unavailable", "unknown"],
            },
        },
    }
    database.command(
        "collMod",
        "hospitals",
        validator={**validator, "$jsonSchema": updated_schema},
    )


def _ensure_user_health_fields_allowed(database: Database) -> None:
    """Extend a strict existing users validator for optional, consented profile fields."""
    collections = database.command("listCollections", filter={"name": "users"})
    entries = collections.get("cursor", {}).get("firstBatch", [])
    if not entries:
        return

    validator = entries[0].get("options", {}).get("validator", {})
    schema = validator.get("$jsonSchema")
    if not isinstance(schema, dict) or schema.get("additionalProperties") is not False:
        return
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise RuntimeError("The users MongoDB validator has no JSON Schema properties.")

    additions = {
        "age": {"bsonType": ["int", "null"], "minimum": 1, "maximum": 120},
        "medical_conditions": {
            "bsonType": "array",
            "maxItems": 10,
            "items": {"bsonType": "string", "minLength": 1, "maxLength": 300},
        },
    }
    if all(field in properties for field in additions):
        return

    updated_schema = {**schema, "properties": {**properties, **additions}}
    database.command(
        "collMod",
        "users",
        validator={**validator, "$jsonSchema": updated_schema},
    )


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


def _users():
    if _database is None:
        raise RuntimeError("MongoDB storage is not initialized; call init_db() during startup")
    return _database["users"]


def _user_sessions():
    if _database is None:
        raise RuntimeError("MongoDB storage is not initialized; call init_db() during startup")
    return _database["user_sessions"]


def _hospital_alerts():
    if _database is None:
        raise RuntimeError("MongoDB storage is not initialized; call init_db() during startup")
    return _database["hospital_alerts"]


def create_user(
    username: str,
    full_name: str,
    password_hash: str,
    age: int | None,
    blood_type: str | None,
    medical_condition: str | None,
    medical_consent: bool,
    emergency_contact: dict[str, str] | None,
    emergency_contact_consent: bool,
) -> Optional[dict]:
    """Create an account matching the existing MongoDB users validator."""
    user = {
        "username": username,
        "full_name": full_name,
        "password_hash": password_hash,
        "medical_consent": medical_consent,
        "created_at": datetime.now(timezone.utc),
    }
    if medical_consent:
        if age is None:
            raise ValueError("Consented medical profiles require an age.")
        user["age"] = age
        user["blood_type"] = blood_type
        user["medical_conditions"] = [medical_condition] if medical_condition else []
        user["consent_given_at"] = datetime.now(timezone.utc)
    if emergency_contact_consent:
        if emergency_contact is None:
            raise ValueError("Consent for an emergency contact requires contact details.")
        user["emergency_contacts"] = [emergency_contact]
    try:
        result = _users().insert_one(user)
    except DuplicateKeyError:
        return None
    return _public_user_profile({**user, "id": str(result.inserted_id)})


def get_user_by_username(username: str) -> Optional[dict]:
    user = _users().find_one({"username": username})
    if user:
        user["id"] = str(user["_id"])
    return user


def get_user_by_id(user_id: str) -> Optional[dict]:
    from bson import ObjectId

    if not ObjectId.is_valid(user_id):
        return None
    user = _users().find_one({"_id": ObjectId(user_id)})
    if not user:
        return None
    return _public_user_profile({**user, "id": str(user["_id"])})


def _public_user_profile(user: dict) -> dict:
    profile = {
        "id": user["id"],
        "username": user["username"],
        "full_name": user["full_name"],
    }
    for field in ("blood_type", "emergency_contacts"):
        if field in user:
            profile[field] = user[field]
    return profile


def update_user_responder_profile(
    user_id: str,
    blood_type: str | None,
    medical_consent: bool,
    emergency_contact: dict[str, str] | None,
    emergency_contact_consent: bool,
) -> dict:
    from bson import ObjectId

    if not ObjectId.is_valid(user_id):
        raise ValueError("Invalid user ID.")

    update: dict = {"$set": {}}
    if medical_consent:
        update["$set"]["medical_consent"] = True
        update["$set"]["blood_type"] = blood_type
        update["$set"]["consent_given_at"] = datetime.now(timezone.utc)
    if emergency_contact_consent:
        if emergency_contact is None:
            raise ValueError("Emergency-contact consent requires contact details.")
        update["$set"]["emergency_contacts"] = [emergency_contact]

    user = _users().find_one_and_update(
        {"_id": ObjectId(user_id)},
        update,
        return_document=ReturnDocument.AFTER,
    )
    if user is None:
        raise ValueError("User profile was not found.")
    return _public_user_profile({**user, "id": str(user["_id"])})


def create_user_session(user_id: str, token: str, lifetime_days: int = 30) -> None:
    _user_sessions().insert_one(
        {
            "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "user_id": user_id,
            "expires_at": datetime.now(timezone.utc) + timedelta(days=lifetime_days),
        }
    )


def get_user_for_token(token: str) -> Optional[dict]:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    session = _user_sessions().find_one(
        {"token_hash": token_hash, "expires_at": {"$gt": datetime.now(timezone.utc)}}
    )
    return get_user_by_id(session["user_id"]) if session else None


def delete_user_session(token: str) -> None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    _user_sessions().delete_one({"token_hash": token_hash})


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
    user_id: str | None,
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
    if user_id is not None:
        document["user_id"] = user_id
    _alerts().insert_one(document)
    return row_to_alert(document)


def create_alert(
    alert_id: str,
    received_at: float,
    data_json: str,
    analysis: dict,
    idempotency_key: str | None,
    user_id: str | None = None,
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
            alert = _insert_alert(
                alert_id, received_at, data_json, analysis, idempotency_key, user_id
            )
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
                    "query": {
                        "verification_status": "verified",
                        "availability_status": {"$ne": "unavailable"},
                    },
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
                "availability_status": hospital.get("availability_status", "unknown"),
            }
        )
    return results


def list_hospitals() -> list[dict]:
    """Return all seeded hospitals for display, including unverified records."""
    documents = _database["hospitals"].find(
        {},
        {
            "name": 1,
            "location": 1,
            "capabilities": 1,
            "verification_status": 1,
            "availability_status": 1,
            "phone": 1,
        },
    ).sort("name", ASCENDING)
    return [
        {
            "name": hospital["name"],
            "lat": hospital["location"]["coordinates"][1],
            "lng": hospital["location"]["coordinates"][0],
            "capabilities": hospital["capabilities"],
            "verification_status": hospital["verification_status"],
            "availability_status": hospital.get("availability_status", "unknown"),
            "phone": hospital.get("phone"),
        }
        for hospital in documents
    ]


def create_hospital_alert(
    alert_id: str,
    hospital_name: str,
    received_at: float,
    distance_km: float,
    route_type: str,
) -> tuple[bool, dict]:
    try:
        result = _hospital_alerts().update_one(
            {"alert_id": alert_id},
            {
                "$setOnInsert": {
                    "alert_id": alert_id,
                    "hospital_name": hospital_name,
                    "received_at": received_at,
                    "distance_km": distance_km,
                    "route_type": route_type,
                    "dashboard_status": "new",
                    "sms_status": "pending",
                }
            },
            upsert=True,
        )
    except DuplicateKeyError:
        result = None
    delivery = _hospital_alerts().find_one({"alert_id": alert_id}, {"_id": 0})
    if delivery is None:
        raise RuntimeError("Hospital alert assignment was not persisted.")
    return result is not None and result.upserted_id is not None, delivery


def set_alert_hospital_name(alert_id: str, hospital_name: str) -> Optional[dict]:
    updated = _alerts().find_one_and_update(
        {"id": alert_id},
        {"$set": {"hospital_name": hospital_name}},
        return_document=ReturnDocument.AFTER,
    )
    return row_to_alert(updated) if updated else None


def get_hospital_alert(alert_id: str, hospital_name: str) -> Optional[dict]:
    return _hospital_alerts().find_one(
        {"alert_id": alert_id, "hospital_name": hospital_name},
        {"_id": 0},
    )


def get_hospital_alert_for_alert(alert_id: str) -> Optional[dict]:
    return _hospital_alerts().find_one({"alert_id": alert_id}, {"_id": 0})


def list_hospital_alerts(hospital_name: str) -> list[dict]:
    deliveries = _hospital_alerts().find(
        {"hospital_name": hospital_name},
        {"_id": 0},
    ).sort("received_at", DESCENDING)
    results = []
    for delivery in deliveries:
        alert = get_alert(delivery["alert_id"])
        if alert is not None:
            results.append({"delivery": delivery, "alert": alert})
    return results


def acknowledge_hospital_alert(alert_id: str, hospital_name: str) -> Optional[dict]:
    _hospital_alerts().update_one(
        {
            "alert_id": alert_id,
            "hospital_name": hospital_name,
            "dashboard_status": "new",
        },
        {"$set": {"dashboard_status": "acknowledged", "acknowledged_at": time.time()}},
    )
    return get_hospital_alert(alert_id, hospital_name)


def update_hospital_sms_status(
    alert_id: str,
    hospital_name: str,
    sms_status: str,
    sms_error: str | None = None,
) -> Optional[dict]:
    fields: dict[str, str] = {"sms_status": sms_status}
    update: dict[str, object] = {"$set": fields}
    if sms_error is None:
        update["$unset"] = {"sms_error": ""}
    else:
        fields["sms_error"] = sms_error
    _hospital_alerts().update_one(
        {"alert_id": alert_id, "hospital_name": hospital_name},
        update,
    )
    return get_hospital_alert(alert_id, hospital_name)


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


def get_alert_user_id(alert_id: str) -> Optional[str]:
    document = _alerts().find_one({"id": alert_id}, {"user_id": 1})
    return document.get("user_id") if document else None


def set_analysis(alert_id: str, analysis: dict) -> bool:
    result = _alerts().update_one({"id": alert_id}, {"$set": {"analysis": analysis}})
    return result.matched_count == 1


def row_to_alert(document: dict) -> dict:
    alert = {
        "id": document["id"],
        "received_at": document["received_at"],
        "status": document["status"],
        "data": document["data"],
        "analysis": document.get("analysis", {}),
    }
    if "hospital_name" in document:
        alert["hospital_name"] = document["hospital_name"]
    return alert


def get_alert(alert_id: str) -> Optional[dict]:
    document = _alerts().find_one({"id": alert_id})
    return row_to_alert(document) if document else None


def list_alerts() -> list[dict]:
    documents = _alerts().find().sort("received_at", DESCENDING)
    return [row_to_alert(document) for document in documents]
