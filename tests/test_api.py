"""API, persistence, real-time, and static-front-end integration tests."""
import os
import uuid

TEST_DB_NAME = f"solvex_test_{uuid.uuid4().hex}"
os.environ["SOLVEX_MONGODB_URI"] = f"mongodb://localhost:27017/{TEST_DB_NAME}"

import pytest  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402
from solvex.analysis import compute_severity  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def isolate_mongodb_test_database():
    mongo = MongoClient(os.environ["SOLVEX_MONGODB_URI"], serverSelectionTimeoutMS=5000)
    mongo.admin.command("ping")
    try:
        yield
    finally:
        mongo.drop_database(TEST_DB_NAME)
        mongo.close()


ALERT = {
    "device_id": "phone-1",
    "lat": 36.7538,
    "lng": 3.0588,
    "source": "simulated",
    "impact_g": 8.5,
    "rollover": True,
    "speed_before": 72,
    "conscious": False,
    "victims": 2,
}


def test_full_flow():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "snapshot"

            # create -> dashboard gets it live
            r = client.post("/alerts", json=ALERT)
            assert r.status_code == 201
            alert_id = r.json()["id"]
            assert r.json()["status"] == "received"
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


def test_validation():
    with TestClient(app) as client:
        assert client.post("/alerts", json={**ALERT, "lat": 999}).status_code == 422
        assert client.post("/alerts", json={"lat": 1}).status_code == 422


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
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()  # snapshot
            alert_id = client.post("/alerts", json=ALERT).json()["id"]
            ws.receive_json()  # alert_created

            r = client.patch(f"/alerts/{alert_id}/details", json={"conscious": True, "victims": 3})
            assert r.status_code == 200
            assert r.json()["data"]["conscious"] is True and r.json()["data"]["victims"] == 3
            assert r.json()["data"]["impact_g"] == 8.5  # untouched fields survive
            assert ws.receive_json()["type"] == "alert_updated"

        assert client.patch(f"/alerts/{alert_id}/details", json={}).status_code == 422
        assert client.patch("/alerts/nope/details", json={"victims": 2}).status_code == 404
        assert client.get("/victim/").status_code == 200
        assert client.get("/dashboard/").status_code == 200
        assert client.get("/dashboard/vendor/leaflet/leaflet.js").status_code == 200
        assert client.get("/", follow_redirects=False).status_code in (302, 307)
        assert client.get("/docs", follow_redirects=False).status_code in (302, 307)
        assert client.get("/api-docs").status_code == 200
