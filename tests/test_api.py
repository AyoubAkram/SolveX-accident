"""API, persistence, real-time, and static-front-end integration tests."""
import asyncio
import io
import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError

TEST_DB_NAME = f"solvex_test_{uuid.uuid4().hex}"
os.environ["SOLVEX_MONGODB_URI"] = f"mongodb://localhost:27017/{TEST_DB_NAME}"

import pytest  # noqa: E402
import httpx  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402
from solvex.analysis import compute_severity  # noqa: E402
from solvex import routes as api_routes  # noqa: E402
from solvex.security import create_signature  # noqa: E402
from solvex.routing import nearest_hospital_route  # noqa: E402
from solvex import sms_gateway  # noqa: E402
from solvex.storage import (  # noqa: E402
    _ensure_alert_user_id_allowed,
    _ensure_hospital_availability_allowed,
    _ensure_user_health_fields_allowed,
    create_hospital_alert,
    claim_nonce,
    hit_rate_limit,
)


@pytest.fixture(scope="session", autouse=True)
def isolate_mongodb_test_database():
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    mongo.admin.command("ping")
    try:
        yield
    finally:
        mongo.drop_database(TEST_DB_NAME)
        mongo.close()


@pytest.fixture(autouse=True)
def clear_test_alerts(isolate_mongodb_test_database):
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    mongo[TEST_DB_NAME]["alerts"].delete_many({})
    mongo[TEST_DB_NAME]["hospital_alerts"].delete_many({})
    yield
    mongo.close()


ALERT = {
    "device_id": "phone-1",
    "lat": 36.7538,
    "lng": 3.0588,
    "source": "simulated",
    "impact_g": 8.5,
    "rollover": True,
    "speed_before": 72,
    "speed_after": 0,
    "detection_confidence": 0.95,
    "detection_reason": "hard impact; speed dropped after impact",
    "conscious": False,
    "victims": 2,
}


def test_full_flow():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json() == {"type": "snapshot", "alerts": []}

            # create -> dashboard gets it live
            r = client.post("/alerts", json=ALERT)
            assert r.status_code == 201
            alert_id = r.json()["id"]
            assert r.json()["status"] == "received"
            assert r.json()["analysis"]["severity"]["level"] == "red"
            assert "major speed drop after impact" in r.json()["analysis"]["severity"]["reasons"]
            assert r.json()["data"]["speed_after"] == 0
            assert r.json()["data"]["detection_confidence"] == 0.95
            assert r.json()["data"]["detection_reason"] == ALERT["detection_reason"]
            msg = ws.receive_json()
            assert msg["type"] == "alert_created" and msg["alert"]["id"] == alert_id

            # valid transition -> broadcast
            r = client.patch(f"/alerts/{alert_id}", json={"status": "dispatched"})
            assert r.status_code == 200
            assert ws.receive_json()["type"] == "alert_updated"

            # invalid transition rejected
            r = client.patch(f"/alerts/{alert_id}", json={"status": "received"})
            assert r.status_code == 409

        # list + detail
        assert any(a["id"] == alert_id for a in client.get("/alerts").json())
        assert client.get(f"/alerts/{alert_id}").json()["data"]["victims"] == 2
        assert client.get("/alerts/nope").status_code == 404
        assert client.get("/openapi.json").status_code == 200


def test_validation():
    with TestClient(app) as client:
        assert client.post("/alerts", json={**ALERT, "lat": 999}).status_code == 422
        assert client.post("/alerts", json={"lat": 1}).status_code == 422
        sensor_alert = {**ALERT, "source": "sensor"}
        sensor_alert.pop("rollover")
        response = client.post("/alerts", json=sensor_alert)
        assert response.status_code == 201
        assert response.json()["data"]["rollover"] is None


def test_mobile_accounts_and_owned_alerts():
    username = f"driver_{uuid.uuid4().hex[:20]}"
    other_username = f"other_{uuid.uuid4().hex[:20]}"
    password = "SafeTestPassphrase123"
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    db = mongo[TEST_DB_NAME]
    with TestClient(app) as client:
        db.command(
            "collMod",
            "users",
            validator={
                "$jsonSchema": {
                    "bsonType": "object",
                    "required": [
                        "username",
                        "full_name",
                        "password_hash",
                        "medical_consent",
                        "created_at",
                    ],
                    "additionalProperties": False,
                    "properties": {
                        "_id": {"bsonType": "objectId"},
                        "username": {"bsonType": "string", "minLength": 3, "maxLength": 40},
                        "full_name": {"bsonType": "string", "minLength": 1},
                        "password_hash": {
                            "bsonType": "string",
                            "pattern": r"^\$argon2id\$",
                        },
                        "blood_type": {
                            "bsonType": ["string", "null"],
                            "enum": ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", None],
                        },
                        "medical_consent": {"bsonType": "bool"},
                        "consent_given_at": {"bsonType": ["date", "null"]},
                        "emergency_contacts": {
                            "bsonType": "array",
                            "maxItems": 3,
                            "items": {
                                "bsonType": "object",
                                "required": ["name", "phone", "relation"],
                                "additionalProperties": False,
                                "properties": {
                                    "name": {"bsonType": "string", "minLength": 1},
                                    "phone": {"bsonType": "string", "minLength": 5},
                                    "relation": {"bsonType": "string", "minLength": 1},
                                },
                            },
                        },
                        "created_at": {"bsonType": "date"},
                    },
                }
            },
            validationLevel="strict",
            validationAction="error",
        )
        _ensure_user_health_fields_allowed(db)
        user_schema = db.command(
            "listCollections", filter={"name": "users"}
        )["cursor"]["firstBatch"][0]["options"]["validator"]["$jsonSchema"]
        assert user_schema["properties"]["age"]["minimum"] == 1
        assert user_schema["properties"]["medical_conditions"]["maxItems"] == 10
        try:
            signup = client.post(
                "/auth/signup",
                json={
                    "username": username.upper(),
                    "full_name": "  Test Driver  ",
                    "password": password,
                    "age": 34,
                    "blood_type": "O+",
                    "has_medical_condition": True,
                    "medical_condition": "Asthma",
                    "medical_consent": True,
                    "emergency_contact_name": "Sam Driver",
                    "emergency_contact_phone": "+213555010203",
                    "emergency_contact_relation": "Sibling",
                    "emergency_contact_consent": True,
                },
            )
            assert signup.status_code == 201, signup.text
            account = signup.json()
            assert account["user"] == {
                "id": account["user"]["id"],
                "username": username,
                "full_name": "Test Driver",
                "blood_type": "O+",
                "emergency_contacts": [
                    {"name": "Sam Driver", "phone": "+213555010203", "relation": "Sibling"}
                ],
            }

            stored_user = db["users"].find_one({"username": username})
            assert set(stored_user) == {
                "_id",
                "username",
                "full_name",
                "password_hash",
                "medical_consent",
                "age",
                "blood_type",
                "medical_conditions",
                "consent_given_at",
                "emergency_contacts",
                "created_at",
            }
            assert stored_user["password_hash"].startswith("$argon2id$")
            assert stored_user["password_hash"] != password
            assert stored_user["medical_consent"] is True
            assert stored_user["age"] == 34
            assert stored_user["blood_type"] == "O+"
            assert stored_user["medical_conditions"] == ["Asthma"]
            assert stored_user["consent_given_at"] is not None
            assert stored_user["emergency_contacts"] == [
                {"name": "Sam Driver", "phone": "+213555010203", "relation": "Sibling"}
            ]

            incomplete_consent = client.post(
                "/auth/signup",
                json={
                    "username": f"consent_{uuid.uuid4().hex[:16]}",
                    "full_name": "Consent Check",
                    "password": password,
                    "medical_consent": True,
                },
            )
            assert incomplete_consent.status_code == 422
            missing_contact_fields = client.post(
                "/auth/signup",
                json={
                    "username": f"contact_{uuid.uuid4().hex[:16]}",
                    "full_name": "Contact Consent Check",
                    "password": password,
                    "emergency_contact_consent": True,
                },
            )
            assert missing_contact_fields.status_code == 422
            unconsented_contact = client.post(
                "/auth/signup",
                json={
                    "username": f"privacy_{uuid.uuid4().hex[:16]}",
                    "full_name": "Contact Privacy Check",
                    "password": password,
                    "emergency_contact_name": "Sam Driver",
                    "emergency_contact_phone": "+213555010203",
                    "emergency_contact_relation": "Sibling",
                    "emergency_contact_consent": False,
                },
            )
            assert unconsented_contact.status_code == 422

            assert client.post(
                "/auth/signup",
                json={
                    "username": username,
                    "full_name": "Duplicate",
                    "password": password,
                },
            ).status_code == 409

            login = client.post(
                "/auth/login", json={"username": username, "password": password}
            )
            assert login.status_code == 200
            assert login.json()["user"] == account["user"]
            token = login.json()["token"]
            headers = {"Authorization": f"Bearer {token}"}
            assert client.get("/auth/me", headers=headers).json() == account["user"]
            assert client.post(
                "/auth/login", json={"username": username, "password": "wrong"}
            ).status_code == 401
            assert client.post(
                "/alerts",
                json={**ALERT, "device_id": f"expired-{uuid.uuid4().hex}"},
                headers={"Authorization": "Bearer expired-token"},
            ).status_code == 401

            stored_session = db["user_sessions"].find_one(
                {"user_id": account["user"]["id"]}
            )
            assert stored_session["token_hash"] != token
            alert = client.post(
                "/alerts",
                json={**ALERT, "device_id": f"account-{uuid.uuid4().hex}"},
                headers=headers,
            )
            assert alert.status_code == 201
            alert_id = alert.json()["id"]
            stored_alert = db["alerts"].find_one({"id": alert_id})
            assert stored_alert["user_id"] == account["user"]["id"]

            other = client.post(
                "/auth/signup",
                json={
                    "username": other_username,
                    "full_name": "Other Driver",
                    "password": password,
                    "medical_consent": False,
                },
            )
            assert other.status_code == 201, other.text
            other_user = db["users"].find_one({"username": other_username})
            assert other_user["medical_consent"] is False
            assert "age" not in other_user
            assert "blood_type" not in other_user
            assert "medical_conditions" not in other_user
            other = other.json()
            other_login = client.post(
                "/auth/login",
                json={"username": other_username, "password": password},
            )
            assert other_login.status_code == 200
            other_headers = {
                "Authorization": f"Bearer {other_login.json()['token']}",
            }
            profile = client.patch(
                "/auth/profile",
                headers=other_headers,
                json={
                    "blood_type": "A+",
                    "medical_consent": True,
                    "emergency_contact_name": "Alex Driver",
                    "emergency_contact_phone": "+213555010204",
                    "emergency_contact_relation": "Parent",
                    "emergency_contact_consent": True,
                },
            )
            assert profile.status_code == 200, profile.text
            assert profile.json()["blood_type"] == "A+"
            assert profile.json()["emergency_contacts"] == [
                {"name": "Alex Driver", "phone": "+213555010204", "relation": "Parent"}
            ]
            updated_profile = db["users"].find_one({"username": other_username})
            assert updated_profile["blood_type"] == "A+"
            assert updated_profile["medical_consent"] is True
            assert updated_profile["emergency_contacts"] == profile.json()["emergency_contacts"]
            assert client.patch(
                "/auth/profile",
                headers={"Authorization": "Bearer invalid"},
                json={
                    "emergency_contact_consent": True,
                    "emergency_contact_name": "Alex",
                    "emergency_contact_phone": "+213555010204",
                    "emergency_contact_relation": "Parent",
                },
            ).status_code == 401
            denied = client.patch(
                f"/alerts/{alert_id}/details",
                json={"conscious": True},
                headers={"Authorization": f"Bearer {other['token']}"},
            )
            assert denied.status_code == 403
            assert client.patch(
                f"/alerts/{alert_id}/details",
                json={"conscious": True},
                headers=headers,
            ).status_code == 200

            assert client.post("/auth/logout", headers=headers).status_code == 204
            assert client.get("/auth/me", headers=headers).status_code == 401
        finally:
            user_ids = [
                str(user["_id"])
                for user in db["users"].find(
                    {"username": {"$in": [username, other_username]}}, {"_id": 1}
                )
            ]
            db["user_sessions"].delete_many({"user_id": {"$in": user_ids}})
            db["users"].delete_many({"username": {"$in": [username, other_username]}})
            mongo.close()


def test_login_accepts_existing_argon2id_user_schema():
    username = f"existing_{uuid.uuid4().hex[:16]}"
    password = "ExistingSchemaPassphrase42"
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    with TestClient(app) as client:
        db = mongo[TEST_DB_NAME]
        from solvex.accounts import hash_password

        db["users"].insert_one(
            {
                "username": username,
                "full_name": "Existing User",
                "password_hash": hash_password(password),
                "medical_consent": False,
                "created_at": datetime.now(timezone.utc),
            }
        )
        try:
            response = client.post(
                "/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200
            assert response.json()["user"]["username"] == username
            assert response.json()["user"]["full_name"] == "Existing User"
        finally:
            user = db["users"].find_one({"username": username}, {"_id": 1})
            if user:
                db["user_sessions"].delete_many({"user_id": str(user["_id"])})
                db["users"].delete_one({"_id": user["_id"]})
            mongo.close()


def test_strict_alert_validator_accepts_optional_user_owner():
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    db = mongo[TEST_DB_NAME]
    with TestClient(app):
        try:
            db.command(
                "collMod",
                "alerts",
                validator={
                    "$jsonSchema": {
                        "bsonType": "object",
                        "required": ["id", "received_at", "status", "data", "analysis"],
                        "additionalProperties": False,
                        "properties": {
                            "_id": {"bsonType": "objectId"},
                            "id": {"bsonType": "string"},
                            "idempotency_key": {"bsonType": "string"},
                            "received_at": {"bsonType": ["double", "int", "long"]},
                            "status": {
                                "enum": ["received", "dispatched", "arrived", "closed"]
                            },
                            "data": {"bsonType": "object"},
                            "analysis": {"bsonType": "object"},
                        },
                    }
                },
                validationLevel="strict",
                validationAction="error",
            )
            _ensure_alert_user_id_allowed(db)
            schema = db.command(
                "listCollections", filter={"name": "alerts"}
            )["cursor"]["firstBatch"][0]["options"]["validator"]["$jsonSchema"]
            assert schema["required"] == [
                "id",
                "received_at",
                "status",
                "data",
                "analysis",
            ]
            assert schema["properties"]["user_id"] == {
                "bsonType": "string",
                "minLength": 1,
            }
            assert schema["properties"]["hospital_name"] == {
                "bsonType": "string",
                "minLength": 1,
                "maxLength": 200,
            }
            db["alerts"].insert_one(
                {
                    "id": "owned-test-alert",
                    "user_id": "test-user-id",
                    "received_at": time.time(),
                    "status": "received",
                    "data": {},
                    "analysis": {},
                }
            )
        finally:
            mongo.close()


def test_strict_hospital_validator_accepts_availability_status():
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    db = mongo[TEST_DB_NAME]
    with TestClient(app):
        try:
            db.command(
                "collMod",
                "hospitals",
                validator={
                    "$jsonSchema": {
                        "bsonType": "object",
                        "required": ["name", "location", "capabilities", "verification_status"],
                        "additionalProperties": False,
                        "properties": {
                            "_id": {"bsonType": "objectId"},
                            "name": {"bsonType": "string", "minLength": 1},
                            "location": {"bsonType": "object"},
                            "capabilities": {"bsonType": "array"},
                            "phone": {"bsonType": "string"},
                            "verification_status": {"enum": ["unverified", "verified"]},
                        },
                    }
                },
                validationLevel="strict",
                validationAction="error",
            )
            _ensure_hospital_availability_allowed(db)
            schema = db.command(
                "listCollections", filter={"name": "hospitals"}
            )["cursor"]["firstBatch"][0]["options"]["validator"]["$jsonSchema"]
            assert schema["properties"]["availability_status"] == {
                "enum": ["available", "limited", "unavailable", "unknown"],
            }
            hospital_name = f"Availability migration {uuid.uuid4().hex[:8]}"
            db["hospitals"].insert_one(
                {
                    "name": hospital_name,
                    "location": {"type": "Point", "coordinates": [3.1, 36.8]},
                    "capabilities": ["emergency"],
                    "verification_status": "unverified",
                }
            )
            update = db["hospitals"].update_one(
                {"name": hospital_name},
                {"$set": {"availability_status": "available"}},
            )
            assert update.modified_count == 1
            db["hospitals"].delete_one({"name": hospital_name})
        finally:
            mongo.close()


def test_idempotency_and_recent_device_deduplication():
    with TestClient(app) as client:
        key = f"alert-{uuid.uuid4().hex}"
        first = client.post("/alerts", json=ALERT, headers={"Idempotency-Key": key})
        assert first.status_code == 201

        repeated = client.post("/alerts", json=ALERT, headers={"Idempotency-Key": key})
        assert repeated.status_code == 200
        assert repeated.json()["id"] == first.json()["id"]

        changed = client.post(
            "/alerts",
            json={**ALERT, "victims": 3},
            headers={"Idempotency-Key": key},
        )
        assert changed.status_code == 409
        assert changed.json()["detail"]["code"] == "idempotency_key_reused"

        duplicate = client.post("/alerts", json=ALERT)
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"]["code"] == "recent_device_alert"


def test_hospital_recommendations_exclude_unverified_records():
    with TestClient(app) as client:
        mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
        hospitals = mongo[TEST_DB_NAME]["hospitals"]
        record_id = hospitals.insert_one(
            {
                "name": "Unverified test hospital",
                "location": {"type": "Point", "coordinates": [3.0588, 36.7538]},
                "capabilities": ["trauma"],
                "verification_status": "unverified",
                "availability_status": "unavailable",
            }
        ).inserted_id
        try:
            response = client.post("/alerts", json=ALERT)
            assert response.status_code == 201
            assert response.json()["analysis"]["hospitals"] == []

            hospitals.update_one(
                {"_id": record_id},
                {"$set": {"verification_status": "verified", "availability_status": "available"}},
            )
            verified_alert = client.post(
                "/alerts",
                json={**ALERT, "device_id": f"verified-{uuid.uuid4().hex}"},
            )
            recommendations = verified_alert.json()["analysis"]["hospitals"]
            assert verified_alert.status_code == 201
            assert len(recommendations) == 1
            assert recommendations[0]["name"] == "Unverified test hospital"
            assert recommendations[0]["verification_status"] == "verified"
            assert recommendations[0]["availability_status"] == "available"
            assert recommendations[0]["distance_km"] == 0.0
        finally:
            hospitals.delete_one({"_id": record_id})
            mongo.close()


def test_hospitals_endpoint_returns_all_locations_and_verification_status():
    with TestClient(app) as client:
        mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
        hospitals = mongo[TEST_DB_NAME]["hospitals"]
        hospitals.insert_many(
            [
                {
                    "name": "Unverified map hospital",
                    "location": {"type": "Point", "coordinates": [3.1, 36.7]},
                    "capabilities": ["trauma"],
                    "verification_status": "unverified",
                },
                {
                    "name": "Verified map hospital",
                    "location": {"type": "Point", "coordinates": [4.1, 35.7]},
                    "capabilities": ["emergency"],
                    "verification_status": "verified",
                },
            ]
        )
        try:
            response = client.get("/hospitals")
            assert response.status_code == 200
            result = response.json()
            assert [hospital["name"] for hospital in result] == [
                "Unverified map hospital",
                "Verified map hospital",
            ]
            assert result[0]["lat"] == 36.7 and result[0]["lng"] == 3.1
            assert result[0]["verification_status"] == "unverified"
            assert result[0]["availability_status"] == "unknown"
            assert result[1]["verification_status"] == "verified"
            assert result[1]["availability_status"] == "unknown"

            dashboard = client.get("/dashboard/").text
            assert 'id="hospitalCount"' in dashboard
            assert 'apiUrl("/hospitals")' in dashboard
            assert "Hospital (unverified)" in dashboard
            assert "availability_status || \"unknown\"" in dashboard
            assert "routing/nearest-hospital?${query}" in dashboard
            assert "loadRoadRouteFallback(alert)" in dashboard
            assert "table/v1/driving/" in dashboard
            assert 'SHORTEST DRIVING ROUTE' in dashboard
            assert "route.geometry.coordinates.map(([lng, lat]) => [lat, lng])" in dashboard
            assert 'class="route-steps"' in dashboard
        finally:
            hospitals.delete_many({"name": {"$in": ["Unverified map hospital", "Verified map hospital"]}})
            mongo.close()


def test_hospital_sms_uses_nearest_verified_road_route_and_includes_case_location(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    names = [f"SMS Road Hospital {uuid.uuid4().hex[:8]}" for _ in range(2)]
    hospitals.insert_many(
        [
            {
                "name": names[0],
                "location": {"type": "Point", "coordinates": [3.1, 36.8]},
                "capabilities": ["trauma"],
                "verification_status": "verified",
                "availability_status": "available",
                "phone": "+213555010101",
            },
            {
                "name": names[1],
                "location": {"type": "Point", "coordinates": [3.2, 36.9]},
                "capabilities": ["emergency"],
                "verification_status": "verified",
                "availability_status": "limited",
                "phone": "+213555010102",
            },
        ]
    )
    sent = {}
    routed_hospitals = {}

    async def choose_road_nearest(lat, lng, candidates):
        routed_hospitals["names"] = {hospital["name"] for hospital in candidates}
        assert lat == ALERT["lat"] and lng == ALERT["lng"]
        return {"hospital": {"name": names[1]}, "distance_km": 12.4}

    monkeypatch.setattr(api_routes, "nearest_hospital_route", choose_road_nearest)
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda phone, message: sent.update(phone=phone, message=message),
    )
    try:
        with TestClient(app) as client:
            alert_response = client.post(
                "/alerts",
                json={**ALERT, "source": "manual", "device_id": f"sms-{uuid.uuid4().hex}"},
            )
            assert alert_response.status_code == 201
            alert = alert_response.json()

            response = client.post("/api/send-sms", json={"alert_id": alert["id"]})
            assert response.status_code == 200, response.text
            assert response.json() == {
                "ok": True,
                "hospital": names[1],
                "distance_km": 12.4,
                "alert_id": alert["id"],
                "sms_status": "accepted",
                "route_type": "road",
            }
            assert routed_hospitals["names"] == set(names)
            assert sent["phone"] == "+213555010102"
            assert f"CASE {alert['id']}" in sent["message"]
            assert "Severity: RED (" in sent["message"]
            assert "Victims: 2; conscious: no" in sent["message"]
            assert f"{ALERT['lat']:.5f},{ALERT['lng']:.5f}" in sent["message"]
            assert f"https://maps.google.com/?q={ALERT['lat']},{ALERT['lng']}" in sent["message"]
            assert "12.4 km by road" in sent["message"]
    finally:
        hospitals.delete_many({"name": {"$in": names}})
        mongo.close()


def test_twilio_rejection_reports_provider_code_without_exposing_response_message(monkeypatch):
    monkeypatch.setenv("SOLVEX_SMS_ENABLED", "true")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC" + "a" * 32)
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15555550123")

    def reject_request(request, timeout):
        raise HTTPError(
            request.full_url,
            400,
            "Bad Request",
            None,
            io.BytesIO(
                b'{"code":21211,"message":"The To phone number is not valid."}'
            ),
        )

    monkeypatch.setattr(sms_gateway, "urlopen", reject_request)
    with pytest.raises(api_routes.HTTPException) as error:
        sms_gateway.send_twilio_sms("+15555550124", "test alert")

    assert error.value.status_code == 502
    assert "Twilio error 21211" in error.value.detail
    assert "phone number" not in error.value.detail


def test_hospital_dashboard_login_inbox_ack_and_tenant_isolation(monkeypatch):
    monkeypatch.setattr(api_routes, "_is_loopback_request", lambda _request: True)
    monkeypatch.setenv(
        "SOLVEX_HOSPITAL_ACCESS_CODES",
        json.dumps(
            {
                "Hospital Inbox A": "a" * 40,
                "Hospital Inbox B": "b" * 40,
            }
        ),
    )
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospitals.insert_many(
        [
            {
                "name": "Hospital Inbox A",
                "location": {"type": "Point", "coordinates": [3.1, 36.8]},
                "capabilities": ["trauma"],
                "verification_status": "verified",
                "availability_status": "available",
                "phone": "+213555010111",
            },
            {
                "name": "Hospital Inbox B",
                "location": {"type": "Point", "coordinates": [3.2, 36.9]},
                "capabilities": ["emergency"],
                "verification_status": "verified",
                "availability_status": "available",
                "phone": "+213555010112",
            },
        ]
    )

    async def route_to_hospital_a(lat, lng, candidates):
        assert lat == ALERT["lat"] and lng == ALERT["lng"]
        return {"hospital": {"name": "Hospital Inbox A"}, "distance_km": 7.3}

    monkeypatch.setattr(api_routes, "nearest_hospital_route", route_to_hospital_a)
    monkeypatch.setattr(api_routes, "send_twilio_sms", lambda *_args: None)
    try:
        with TestClient(app) as hospital_a, TestClient(app) as hospital_b:
            alert_response = hospital_a.post(
                "/alerts",
                json={**ALERT, "device_id": f"hospital-inbox-{uuid.uuid4().hex}"},
            )
            assert alert_response.status_code == 201
            alert = alert_response.json()
            created, _ = create_hospital_alert(
                alert["id"],
                "Hospital Inbox A",
                alert["received_at"],
                7.3,
                "road",
            )
            assert created

            assert hospital_a.get("/api/hospital/alerts").status_code == 401
            blocked_origin = hospital_a.post(
                "/api/hospital/login",
                headers={"Origin": "https://untrusted.example"},
                json={"hospital_name": "Hospital Inbox A", "access_code": "a" * 40},
            )
            assert blocked_origin.status_code == 403
            login_a = hospital_a.post(
                "/api/hospital/login",
                headers={"Origin": "http://127.0.0.1:8001"},
                json={"hospital_name": "Hospital Inbox A", "access_code": "a" * 40},
            )
            assert login_a.status_code == 200
            assert login_a.json()["hospital"] == "Hospital Inbox A"
            assert "samesite=strict" in login_a.headers["set-cookie"].lower()

            dashboard = hospital_a.get("/hospital/")
            assert dashboard.status_code == 200
            assert "Hospital sign in" in dashboard.text

            login_b = hospital_b.post(
                "/api/hospital/login",
                json={"hospital_name": "Hospital Inbox B", "access_code": "b" * 40},
            )
            assert login_b.status_code == 200

            with hospital_a.websocket_connect(
                "/ws/hospital",
                headers={"origin": "http://127.0.0.1:8001"},
            ) as socket:
                snapshot = socket.receive_json()
                assert snapshot["type"] == "hospital_snapshot"
                assert [item["alert"]["id"] for item in snapshot["items"]] == [alert["id"]]

                live_alert_response = hospital_a.post(
                    "/alerts",
                    json={
                        **ALERT,
                        "source": "manual",
                        "device_id": f"hospital-live-{uuid.uuid4().hex}",
                    },
                )
                assert live_alert_response.status_code == 201
                live_alert = live_alert_response.json()
                notification = socket.receive_json()
                assert notification["type"] == "hospital_alert_created"
                assert notification["item"]["alert"]["id"] == live_alert["id"]
                assert notification["item"]["alert"]["hospital_name"] == "Hospital Inbox A"
                assert notification["item"]["delivery"]["hospital_name"] == "Hospital Inbox A"
                fetched_alert = hospital_a.get(f"/alerts/{live_alert['id']}")
                assert fetched_alert.status_code == 200
                assert fetched_alert.json()["hospital_name"] == "Hospital Inbox A"
                sms_update = socket.receive_json()
                assert sms_update["type"] == "hospital_alert_updated"
                assert sms_update["delivery"]["sms_status"] == "accepted"

            inbox_a = hospital_a.get(
                "/api/hospital/alerts",
                headers={"Origin": "http://127.0.0.1:8001"},
            )
            assert inbox_a.status_code == 200
            live_inbox_item = next(
                item for item in inbox_a.json() if item["alert"]["id"] == live_alert["id"]
            )
            assert live_inbox_item["alert"]["hospital_name"] == "Hospital Inbox A"
            assert {item["alert"]["id"] for item in inbox_a.json()} == {
                alert["id"],
                live_alert["id"],
            }
            assert hospital_b.get("/api/hospital/alerts").json() == []
            assert hospital_b.post(f"/api/hospital/alerts/{live_alert['id']}/ack").status_code == 404

            acknowledged = hospital_a.post(f"/api/hospital/alerts/{alert['id']}/ack")
            assert acknowledged.status_code == 200
            assert acknowledged.json()["dashboard_status"] == "acknowledged"

            hospital_a.post("/api/hospital/logout")
            assert hospital_a.get("/api/hospital/me").status_code == 401
    finally:
        hospitals.delete_many({"name": {"$in": ["Hospital Inbox A", "Hospital Inbox B"]}})
        mongo.close()


def test_hospital_demo_login_defaults_to_shared_code_for_all_hospitals_and_is_loopback_only(monkeypatch):
    hospital_names = [
        f"Demo Hospital {uuid.uuid4().hex[:8]}",
        f"Verified Demo Hospital {uuid.uuid4().hex[:8]}",
    ]
    monkeypatch.setenv("SOLVEX_HOSPITAL_ACCESS_CODES", "{}")
    monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_MODE", "true")
    monkeypatch.delenv("SOLVEX_HOSPITAL_DEMO_CODE", raising=False)
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospitals.insert_many(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["trauma"],
            "verification_status": "verified" if index else "unverified",
            "availability_status": "available",
        }
        for index, hospital_name in enumerate(hospital_names)
    )
    try:
        monkeypatch.setattr(api_routes, "_is_loopback_request", lambda _request: True)
        with TestClient(app) as local_client:
            for hospital_name in hospital_names:
                login = local_client.post(
                    "/api/hospital/login",
                    json={"hospital_name": hospital_name, "access_code": "demo123"},
                )
                assert login.status_code == 200
                assert login.json() == {"ok": True, "hospital": hospital_name, "demo": True}

        monkeypatch.setattr(api_routes, "_is_loopback_request", lambda _request: False)
        with TestClient(app) as remote_client:
            for hospital_name in hospital_names:
                login = remote_client.post(
                    "/api/hospital/login",
                    json={"hospital_name": hospital_name, "access_code": "demo123"},
                )
                assert login.status_code == 401
    finally:
        hospitals.delete_many({"name": {"$in": hospital_names}})
        mongo.close()


def test_sms_backup_retries_failed_delivery_without_reassigning_alert(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospital_name = f"SMS Retry Hospital {uuid.uuid4().hex[:8]}"
    hospitals.insert_one(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["trauma"],
            "verification_status": "verified",
            "availability_status": "available",
            "phone": "+213555010121",
        }
    )
    sms_messages = []
    route_calls = []

    async def route_to_retry_hospital(lat, lng, candidates):
        route_calls.append((lat, lng))
        assert [candidate["name"] for candidate in candidates] == [hospital_name]
        return {"hospital": {"name": hospital_name}, "distance_km": 8.1}

    def fail_first_sms(phone, message):
        sms_messages.append((phone, message))
        if len(sms_messages) == 1:
            raise api_routes.HTTPException(502, "Temporary SMS provider failure.")

    monkeypatch.setattr(api_routes, "nearest_hospital_route", route_to_retry_hospital)
    monkeypatch.setattr(api_routes, "claim_sms_attempt", lambda *_args: "claimed")
    monkeypatch.setattr(api_routes, "send_twilio_sms", fail_first_sms)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/alerts",
                json={
                    **ALERT,
                    "source": "manual",
                    "device_id": f"sms-retry-{uuid.uuid4().hex}",
                },
            )
            assert response.status_code == 201
            alert_id = response.json()["id"]
            delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one({"alert_id": alert_id})
            assert delivery["hospital_name"] == hospital_name
            assert delivery["sms_status"] == "failed"
            assert delivery["sms_error"] == "Temporary SMS provider failure."

            retry = client.post("/api/send-sms", json={"alert_id": alert_id})
            assert retry.status_code == 200
            assert retry.json()["sms_status"] == "accepted"
            assert len(sms_messages) == 2
            assert len(route_calls) == 1
            delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one({"alert_id": alert_id})
            assert delivery["hospital_name"] == hospital_name
            assert delivery["sms_status"] == "accepted"
    finally:
        hospitals.delete_one({"name": hospital_name})
        mongo.close()


def test_sms_backup_uses_straight_line_when_road_routing_fails(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospital_name = f"SMS Fallback Hospital {uuid.uuid4().hex[:8]}"
    hospitals.insert_one(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["trauma"],
            "verification_status": "verified",
            "availability_status": "available",
            "phone": "+213555010121",
        }
    )
    sms_messages = []

    async def unavailable_route(*_args):
        raise api_routes.RouteUnavailable("test routing outage")

    monkeypatch.setattr(api_routes, "nearest_hospital_route", unavailable_route)
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda phone, message: sms_messages.append((phone, message)),
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/alerts",
                json={
                    **ALERT,
                    "source": "manual",
                    "device_id": f"sms-fallback-{uuid.uuid4().hex}",
                },
            )
            assert response.status_code == 201
            alert = response.json()

            delivery_response = client.get("/api/hospital/alerts")
            assert delivery_response.status_code == 401
            stored_delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one(
                {"alert_id": alert["id"]},
                {"_id": 0},
            )
            assert stored_delivery["hospital_name"] == hospital_name
            assert stored_delivery["route_type"] == "straight_line_fallback"
            assert stored_delivery["sms_status"] == "accepted"
            assert len(sms_messages) == 1
            assert sms_messages[0][0] == "+213555010121"
            assert "estimated straight-line" in sms_messages[0][1]
            assert f"https://maps.google.com/?q={ALERT['lat']},{ALERT['lng']}" in sms_messages[0][1]
    finally:
        hospitals.delete_one({"name": hospital_name})
        mongo.close()


def test_hospital_dashboard_assignment_does_not_require_sms_phone(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospital_name = f"Dashboard Only Hospital {uuid.uuid4().hex[:8]}"
    hospitals.insert_one(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["trauma"],
            "verification_status": "verified",
            "availability_status": "available",
        }
    )

    async def route_to_dashboard_hospital(lat, lng, candidates):
        assert lat == ALERT["lat"] and lng == ALERT["lng"]
        assert [candidate["name"] for candidate in candidates] == [hospital_name]
        return {"hospital": {"name": hospital_name}, "distance_km": 8.1}

    monkeypatch.setattr(api_routes, "nearest_hospital_route", route_to_dashboard_hospital)
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda *_args: pytest.fail("A hospital without a phone number cannot receive SMS."),
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/alerts",
                json={
                    **ALERT,
                    "source": "manual",
                    "device_id": f"dashboard-no-phone-{uuid.uuid4().hex}",
                },
            )
            assert response.status_code == 201
            delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one(
                {"alert_id": response.json()["id"]},
                {"_id": 0},
            )
            assert delivery["hospital_name"] == hospital_name
            assert delivery["sms_status"] == "unavailable"
    finally:
        hospitals.delete_one({"name": hospital_name})
        mongo.close()


def test_simulated_alert_sms_is_skipped_without_contacting_hospital(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_MODE", "false")
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda *_args: pytest.fail("A simulated alert must not send SMS."),
    )
    with TestClient(app) as client:
        alert_response = client.post(
            "/alerts",
            json={**ALERT, "source": "simulated", "device_id": f"sim-sms-{uuid.uuid4().hex}"},
        )
        assert alert_response.status_code == 201
        response = client.post(
            "/api/send-sms",
            json={"alert_id": alert_response.json()["id"]},
        )
        assert response.status_code == 200
        assert response.json()["skipped"] is True
        assert "Simulation" in response.json()["reason"]


def test_local_demo_assigns_simulated_alert_and_sends_sms(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_MODE", "true")
    monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_CODE", "demo123")
    hospital_name = f"Demo Inbox Hospital {uuid.uuid4().hex[:8]}"
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospitals.insert_one(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["emergency"],
            "verification_status": "unverified",
            "availability_status": "unknown",
            "phone": "+213555010199",
        }
    )
    sms_messages = []

    async def route_to_demo_hospital(lat, lng, candidates):
        assert lat == ALERT["lat"] and lng == ALERT["lng"]
        assert [hospital["name"] for hospital in candidates] == [hospital_name]
        return {"hospital": {"name": hospital_name}, "distance_km": 7.3}

    monkeypatch.setattr(api_routes, "nearest_hospital_route", route_to_demo_hospital)
    monkeypatch.setattr(api_routes, "claim_sms_attempt", lambda *_args: "claimed")
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda phone, message: sms_messages.append((phone, message)),
    )
    monkeypatch.setattr(api_routes, "_is_loopback_request", lambda _request: True)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/alerts",
                json={
                    **ALERT,
                    "source": "simulated",
                    "device_id": f"demo-inbox-{uuid.uuid4().hex}",
                },
            )
            assert response.status_code == 201
            alert_id = response.json()["id"]
            alert_document = mongo[TEST_DB_NAME]["alerts"].find_one({"id": alert_id})
            assert alert_document["hospital_name"] == hospital_name
            delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one(
                {"alert_id": alert_id},
                {"_id": 0},
            )
            assert delivery["hospital_name"] == hospital_name
            assert delivery["sms_status"] == "accepted"
            assert len(sms_messages) == 1
            assert sms_messages[0][0] == "+213555010199"
            assert f"CASE {alert_id}" in sms_messages[0][1]

            login = client.post(
                "/api/hospital/login",
                json={"hospital_name": hospital_name, "access_code": "demo123"},
            )
            assert login.status_code == 200
            inbox = client.get("/api/hospital/alerts")
            assert inbox.status_code == 200
            assert [item["alert"]["id"] for item in inbox.json()] == [alert_id]
            assert inbox.json()[0]["alert"]["hospital_name"] == hospital_name
    finally:
        hospitals.delete_one({"name": hospital_name})
        mongo.close()


def test_local_demo_can_assign_existing_simulated_alert_and_send_sms(monkeypatch):
    monkeypatch.setenv("SOLVEX_CLIENT_KEYS", "")
    monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_MODE", "false")
    hospital_name = f"Demo Existing Inbox {uuid.uuid4().hex[:8]}"
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    hospitals = mongo[TEST_DB_NAME]["hospitals"]
    hospitals.insert_one(
        {
            "name": hospital_name,
            "location": {"type": "Point", "coordinates": [3.1, 36.8]},
            "capabilities": ["emergency"],
            "verification_status": "unverified",
            "availability_status": "unknown",
            "phone": "+213555010198",
        }
    )
    sms_messages = []

    async def route_to_demo_hospital(lat, lng, candidates):
        assert lat == ALERT["lat"] and lng == ALERT["lng"]
        assert [hospital["name"] for hospital in candidates] == [hospital_name]
        return {"hospital": {"name": hospital_name}, "distance_km": 7.3}

    monkeypatch.setattr(api_routes, "nearest_hospital_route", route_to_demo_hospital)
    monkeypatch.setattr(api_routes, "claim_sms_attempt", lambda *_args: "claimed")
    monkeypatch.setattr(
        api_routes,
        "send_twilio_sms",
        lambda phone, message: sms_messages.append((phone, message)),
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/alerts",
                json={
                    **ALERT,
                    "source": "simulated",
                    "device_id": f"demo-old-inbox-{uuid.uuid4().hex}",
                },
            )
            assert response.status_code == 201
            alert_id = response.json()["id"]
            assert mongo[TEST_DB_NAME]["hospital_alerts"].find_one({"alert_id": alert_id}) is None

            monkeypatch.setenv("SOLVEX_HOSPITAL_DEMO_MODE", "true")
            assigned = client.post("/api/send-sms", json={"alert_id": alert_id})
            assert assigned.status_code == 200
            assert assigned.json()["hospital"] == hospital_name
            assert assigned.json()["sms_status"] == "accepted"
            delivery = mongo[TEST_DB_NAME]["hospital_alerts"].find_one(
                {"alert_id": alert_id},
                {"_id": 0},
            )
            assert delivery["sms_status"] == "accepted"
            assert len(sms_messages) == 1
            assert sms_messages[0][0] == "+213555010198"
    finally:
        hospitals.delete_one({"name": hospital_name})
        mongo.close()


def test_road_route_checks_hospital_availability():
    requested_paths = []

    def routing_response(request):
        requested_paths.append(request.url.path)
        if "/table/" in request.url.path:
            return httpx.Response(200, json={"code": "Ok", "distances": [[800]], "durations": [[90]]})
        return httpx.Response(
            200,
            json={
                "code": "Ok",
                "routes": [{
                    "distance": 800,
                    "duration": 90,
                    "geometry": {"type": "LineString", "coordinates": [[3.0, 36.7], [3.01, 36.71]]},
                    "legs": [{"steps": []}],
                }],
            },
        )

    async def get_route():
        async with httpx.AsyncClient(transport=httpx.MockTransport(routing_response)) as client:
            return await nearest_hospital_route(
                36.7,
                3.0,
                [
                    {
                        "name": "Unavailable Hospital",
                        "lat": 36.7001,
                        "lng": 3.0001,
                        "verification_status": "verified",
                        "availability_status": "unavailable",
                    },
                    {
                        "name": "Available Hospital",
                        "lat": 36.71,
                        "lng": 3.01,
                        "verification_status": "verified",
                        "availability_status": "available",
                    },
                    {
                        "name": "Unknown Hospital",
                        "lat": 36.7002,
                        "lng": 3.0002,
                        "verification_status": "verified",
                        "availability_status": "unknown",
                    },
                ],
                client=client,
            )

    route = asyncio.run(get_route())
    assert route["hospital"]["name"] == "Available Hospital"
    assert route["hospital"]["availability_status"] == "available"
    assert all("36.7001" not in path for path in requested_paths)


def test_road_route_retries_transient_provider_error():
    table_attempts = 0

    def routing_response(request):
        nonlocal table_attempts
        if "/table/" in request.url.path:
            table_attempts += 1
            if table_attempts == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={"code": "Ok", "distances": [[800]], "durations": [[90]]})
        return httpx.Response(
            200,
            json={
                "code": "Ok",
                "routes": [{
                    "distance": 800,
                    "duration": 90,
                    "geometry": {"type": "LineString", "coordinates": [[3.0, 36.7], [3.01, 36.71]]},
                    "legs": [{"steps": []}],
                }],
            },
        )

    async def get_route():
        async with httpx.AsyncClient(transport=httpx.MockTransport(routing_response)) as client:
            return await nearest_hospital_route(
                36.7,
                3.0,
                [{"name": "Available Hospital", "lat": 36.71, "lng": 3.01, "availability_status": "available"}],
                client=client,
            )

    route = asyncio.run(get_route())
    assert table_attempts == 2
    assert route["hospital"]["name"] == "Available Hospital"


def test_rate_limit_and_nonce_claiming():
    bucket = f"test:{uuid.uuid4().hex}"
    assert hit_rate_limit(bucket, limit=2, window_seconds=60) == 0
    assert hit_rate_limit(bucket, limit=2, window_seconds=60) == 0
    assert hit_rate_limit(bucket, limit=2, window_seconds=60) >= 1

    nonce = uuid.uuid4().hex
    assert claim_nonce("test-client", nonce, time.time() + 60)
    assert not claim_nonce("test-client", nonce, time.time() + 60)
    expired_nonce = uuid.uuid4().hex
    assert claim_nonce("test-client", expired_nonce, time.time() - 1)
    assert claim_nonce("test-client", expired_nonce, time.time() + 60)


def test_signed_mutation_requires_auth_when_keys_are_configured(monkeypatch):
    secret = bytes.fromhex("ab" * 32)
    monkeypatch.setenv(
        "SOLVEX_CLIENT_KEYS",
        json.dumps({"test-device": {"secret": secret.hex(), "role": "device"}}),
    )
    with TestClient(app) as client:
        assert client.post("/alerts", json=ALERT).status_code == 401

        body = json.dumps(ALERT, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        nonce = uuid.uuid4().hex + "abcd"
        idempotency_key = f"signed-{uuid.uuid4().hex}"
        signature = create_signature(
            secret,
            "POST",
            "/alerts",
            timestamp,
            nonce,
            idempotency_key,
            body,
        )
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
            "X-SolveX-Key-Id": "test-device",
            "X-SolveX-Timestamp": timestamp,
            "X-SolveX-Nonce": nonce,
            "X-SolveX-Signature": signature,
        }
        accepted = client.post("/alerts", content=body, headers=headers)
        assert accepted.status_code == 201
        assert client.post("/alerts", content=body, headers=headers).status_code == 409

        expired_timestamp = str(int(time.time()) - 301)
        expired_nonce = uuid.uuid4().hex + "abcd"
        expired_headers = {
            **headers,
            "X-SolveX-Timestamp": expired_timestamp,
            "X-SolveX-Nonce": expired_nonce,
            "X-SolveX-Signature": create_signature(
                secret,
                "POST",
                "/alerts",
                expired_timestamp,
                expired_nonce,
                idempotency_key,
                body,
            ),
        }
        expired = client.post("/alerts", content=body, headers=expired_headers)
        assert expired.status_code == 401
        assert expired.json()["detail"]["code"] == "expired_request"


def test_health_checks_mongodb():
    with TestClient(app) as client:
        assert client.get("/health").json() == {"ok": True}


def test_severity_estimation_from_motion_data():
    result = compute_severity({"impact_g": 9.5, "speed_before": 82, "rollover": True, "victims": 2})

    assert result["score"] >= 50
    assert result["level"] == "red"
    assert "impact" in " ".join(result["reasons"]).lower()


def test_details_update_and_static():
    with TestClient(app) as client:
        assert client.get("/alerts").json() == []
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()  # snapshot
            alert_id = client.post("/alerts", json=ALERT).json()["id"]
            ws.receive_json()  # alert_created

            r = client.patch(f"/alerts/{alert_id}/details", json={"conscious": True, "victims": 3})
            assert r.status_code == 200
            assert r.json()["data"]["conscious"] is True and r.json()["data"]["victims"] == 3
            assert r.json()["data"]["impact_g"] == 8.5  # untouched fields survive
            assert r.json()["analysis"]["severity"]["score"] == 88
            assert ws.receive_json()["type"] == "alert_updated"

        assert client.patch(f"/alerts/{alert_id}/details", json={}).status_code == 422
        assert client.patch("/alerts/nope/details", json={"victims": 2}).status_code == 404
        victim_page = client.get("/victim/")
        assert victim_page.status_code == 200
        assert '<script src="/shared/api-config.js"></script>' in victim_page.text
        assert "This site returned 404 for" in victim_page.text
        assert "No alert was sent." in victim_page.text
        assert 'apiUrl("/alerts")' in victim_page.text
        assert 'id="sensorCard"' in victim_page.text
        assert 'id="countdown"' in victim_page.text
        assert "class SolveXCrashDetector" in victim_page.text
        assert "confirmDelayMs: 300" in victim_page.text
        assert "impactG: 1.5" in victim_page.text
        assert "severeImpactG: 3" in victim_page.text
        assert "minSpeedKmh: 5" in victim_page.text
        assert "minSpeedDropKmh: 5" in victim_page.text
        assert "Number(qs.get(\"countdown\")) || 3" in victim_page.text
        assert "Expect frequent false alarms." in victim_page.text
        assert 'id="simulate"' in victim_page.text
        assert 'id="simulationNote"' in victim_page.text
        assert 'id="simulate" class="btn small"' in victim_page.text
        assert 'id="simulationNote" class="center"' in victim_page.text
        assert 'id="locationStatus"' in victim_page.text
        assert 'id="requestLocation"' in victim_page.text
        assert 'if (!["localhost", "127.0.0.1"].includes(location.hostname))' in victim_page.text
        assert "Uses your current GPS location; location permission is required." in victim_page.text
        assert 'source: "simulated"' in victim_page.text
        assert 'detection_reason: "Local test simulation; no real crash detected"' in victim_page.text
        assert "navigator.geolocation.watchPosition(" in victim_page.text
        assert "requestLocation();" in victim_page.text
        assert "lat: lastPos.lat" in victim_page.text
        assert "lng: lastPos.lng" in victim_page.text
        assert "Requesting your location. Allow access when the browser asks." in victim_page.text
        assert 'Location is blocked. Allow it for this site in your browser settings, then try again.' in victim_page.text
        assert "Waiting for GPS. Allow location access and try again when the GPS badge shows your accuracy." in victim_page.text
        assert "lat: 0" not in victim_page.text
        assert "lng: 0" not in victim_page.text
        assert 'id="demoMode"' not in victim_page.text
        assert "DEMO_POS" not in victim_page.text
        assert '<script src="/shared/crash-detector.js"></script>' not in victim_page.text
        detector_page = client.get("/motion-detector/")
        assert detector_page.status_code == 200
        assert detector_page.text == victim_page.text
        assert client.get("/detection/").text == victim_page.text
        assert client.get("/dashboard/").status_code == 200
        dashboard_page = client.get("/dashboard/").text
        assert '<script src="/shared/api-config.js"></script>' in dashboard_page
        assert 'apiUrl("/hospitals")' in dashboard_page
        assert 'new URL("/ws", API_BASE_URL || location.origin)' in dashboard_page
        api_config = client.get("/shared/api-config.js")
        assert api_config.status_code == 200
        assert "window.location.hostname}:8000" in api_config.text
        assert '"https://solvex-api.onrender.com"' in api_config.text
        hospital_page = client.get("/hospital/")
        assert hospital_page.status_code == 200
        assert 'apiUrl("/api/hospital/alerts")' in hospital_page.text
        assert client.get("/dashboard/vendor/leaflet/leaflet.js").status_code == 200
        assert client.get("/", follow_redirects=False).status_code in (302, 307)
        assert client.get("/docs", follow_redirects=False).status_code in (302, 307)
        assert client.get("/api-docs").status_code == 200


def test_complete_status_transition_sequence():
    with TestClient(app) as client:
        alert_id = client.post("/alerts", json=ALERT).json()["id"]
        for status in ("dispatched", "arrived", "closed"):
            response = client.patch(f"/alerts/{alert_id}", json={"status": status})
            assert response.status_code == 200
            assert response.json()["status"] == status
        for invalid_status in ("received", "dispatched", "arrived", "closed"):
            assert client.patch(
                f"/alerts/{alert_id}", json={"status": invalid_status}
            ).status_code == 409
