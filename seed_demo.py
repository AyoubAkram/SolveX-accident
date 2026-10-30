"""DEV ONLY: fill the dashboard with realistic demo alerts, including a fake `analysis` block.

The real severity + hospital engine (analysis.py) will produce `analysis` itself; until it exists,
this lets the dashboard owner and the pitch owner see the dashboard with real-looking data.

    python seed_demo.py            # server must be running on localhost:8000
    BASE=http://localhost:8000 SOLVEX_MONGODB_URI=mongodb://localhost:27017/alert_system python seed_demo.py

Hospital names/positions below are PLACEHOLDERS (approximate, central Algiers). Replace with real OSM data.
"""
import json
import math
import os
import urllib.request

from dotenv import load_dotenv

load_dotenv()

BASE = os.environ.get("BASE", "http://localhost:8000")

from solvex.storage import close_db, init_db, set_analysis

HOSPITALS = [
    {"name": "Demo Hospital A (trauma centre)", "lat": 36.7469, "lng": 3.0590, "capabilities": ["trauma", "icu", "neurosurgery"]},
    {"name": "Demo Hospital B (general)",       "lat": 36.7340, "lng": 3.0860, "capabilities": ["emergency", "icu"]},
    {"name": "Demo Hospital C (general)",       "lat": 36.7790, "lng": 3.0510, "capabilities": ["emergency"]},
    {"name": "Demo Hospital D (trauma centre)", "lat": 36.7260, "lng": 3.1700, "capabilities": ["trauma", "icu"]},
]


def km(a, b, c, d):  # haversine
    p = math.pi / 180
    x = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def hospitals_for(lat, lng, need):
    rows = []
    for h in HOSPITALS:
        dist = km(lat, lng, h["lat"], h["lng"])
        rows.append({**h, "distance_km": round(dist, 1), "eta_min": max(3, round(dist / 35 * 60)),
                     "ok": need in h["capabilities"]})
    rows.sort(key=lambda r: (not r["ok"], r["distance_km"]))
    for i, r in enumerate(rows):
        r["why"] = (f"closest with {need}" if r["ok"] and i == 0 else f"has {need}" if r["ok"] else "nearby, no " + need + " unit")
        r.pop("ok")
    return rows[:3]


SCENARIOS = [
    dict(lat=36.7229, lng=3.1840, impact_g=16, speed_before=100, rollover=True, conscious=False, bleeding=True, victims=3,
         score=92, level="red", need="trauma",
         reasons=["rollover", "speed 100 km/h", "victim not conscious", "heavy bleeding", "3 victims"]),
    dict(lat=36.7270, lng=3.0820, impact_g=9, speed_before=70, rollover=False, conscious=True, bleeding=False, victims=2,
         score=58, level="orange", need="emergency", reasons=["speed 70 km/h", "2 victims"], status="dispatched"),
    dict(lat=36.7900, lng=3.0490, impact_g=4, speed_before=30, rollover=False, conscious=True, bleeding=False, victims=1,
         score=22, level="green", need="emergency", reasons=["low speed", "victim conscious"]),
    dict(lat=36.7600, lng=3.0000, impact_g=3, speed_before=20, rollover=False, conscious=True, bleeding=False, victims=1,
         score=12, level="green", need="emergency", reasons=["low speed"], status="closed"),
]


def call(path, method="GET", body=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())


init_db()
try:
    for i, s in enumerate(SCENARIOS):
        alert = call("/alerts", "POST", {
            "device_id": f"demo-{i + 1}", "lat": s["lat"], "lng": s["lng"], "accuracy": 12, "source": "simulated",
            "impact_g": s["impact_g"], "speed_before": s["speed_before"], "rollover": s["rollover"],
            "conscious": s["conscious"], "bleeding": s["bleeding"], "victims": s["victims"]})
        analysis = {"severity": {"score": s["score"], "level": s["level"], "reasons": s["reasons"]},
                    "hospitals": hospitals_for(s["lat"], s["lng"], s["need"])}
        if not set_analysis(alert["id"], analysis):
            raise RuntimeError(f"Could not add demo analysis to alert {alert['id']}")
        call(f"/alerts/{alert['id']}/details", "PATCH", {"victims": s["victims"]})  # re-broadcasts the alert WITH its analysis
        if s.get("status") in ("dispatched", "closed"):
            call(f"/alerts/{alert['id']}", "PATCH", {"status": "dispatched"})
        if s.get("status") == "closed":
            call(f"/alerts/{alert['id']}", "PATCH", {"status": "closed"})
        print("seeded", alert["id"], s["level"])
finally:
    close_db()
