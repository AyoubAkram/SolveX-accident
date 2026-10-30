"""API, persistence, real-time, and static-front-end integration tests."""
import json
import os
import time
import uuid

TEST_DB_NAME = f"solvex_test_{uuid.uuid4().hex}"
os.environ["SOLVEX_MONGODB_URI"] = f"mongodb://localhost:27017/{TEST_DB_NAME}"

import pytest  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402
from solvex.analysis import compute_severity  # noqa: E402
from solvex.security import create_signature  # noqa: E402
from solvex.storage import claim_nonce, hit_rate_limit  # noqa: E402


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
            }
        ).inserted_id
        try:
            response = client.post("/alerts", json=ALERT)
            assert response.status_code == 201
            assert response.json()["analysis"]["hospitals"] == []

            hospitals.update_one({"_id": record_id}, {"$set": {"verification_status": "verified"}})
            verified_alert = client.post(
                "/alerts",
                json={**ALERT, "device_id": f"verified-{uuid.uuid4().hex}"},
            )
            recommendations = verified_alert.json()["analysis"]["hospitals"]
            assert verified_alert.status_code == 201
            assert len(recommendations) == 1
            assert recommendations[0]["name"] == "Unverified test hospital"
            assert recommendations[0]["verification_status"] == "verified"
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
            assert result[1]["verification_status"] == "verified"

            dashboard = client.get("/dashboard/").text
            assert 'id="hospitalCount"' in dashboard
            assert 'apiUrl("/hospitals")' in dashboard
            assert "Hospital (unverified)" in dashboard
        finally:
            hospitals.delete_many({"name": {"$in": ["Unverified map hospital", "Verified map hospital"]}})
            mongo.close()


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
        assert (
            'window.SOLVEX_API_BASE_URL = isLocalHost ? "" : '
            '"https://solvex-api.onrender.com";'
        ) in api_config.text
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
