# SolveX

SolveX is an early prototype for sending vehicle-crash alerts from a phone to a
dispatcher dashboard. This repository is a collaboration-ready skeleton: the
API, MongoDB storage, WebSocket updates, victim page, dashboard, and demo data
are connected. Device authentication, rate limiting, deduplication, production
crash detection, and real severity/hospital recommendations are not implemented.

## Run locally on Windows

Start the MongoDB Community Server Windows service, then run these commands in
PowerShell from the project folder. They use the virtual environment directly,
so PowerShell script activation is not required:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
mongosh "mongodb://localhost:27017/alert_system" .\db\init.js
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --env-file .env --host 127.0.0.1 --port 8000
```

The MongoDB setup command creates or updates the collections, validators, and
indexes. The API defaults to
`mongodb://localhost:27017/alert_system`; set `SOLVEX_MONGODB_URI` in your
environment or `.env` to use another MongoDB URI. The server verifies MongoDB
at startup and exits with an error if it cannot connect.
The initializer also upserts the 20 hospital records in `db/init.js` by name,
so rerunning it does not create duplicates. Their coordinates and capability
labels were supplied for this project and are explicitly marked
`verification_status: "unverified"`. Confirm them with authoritative sources
before using them for operational decisions; the application does not yet
automatically recommend hospitals from this collection.

Keep the server terminal open. Open these URLs:

- Dispatcher dashboard: <http://127.0.0.1:8000/dashboard/>
- Victim app: <http://127.0.0.1:8000/victim/?countdown=3>
- API reference: <http://127.0.0.1:8000/api-docs>
- Health check: <http://127.0.0.1:8000/health>

The root URL redirects to the dashboard. `/docs` also redirects to the
dashboard; use `/api-docs` for the Swagger API reference.

To load the fake demo alerts, open a second PowerShell window in the project
folder and run:

```powershell
.\.venv\Scripts\python.exe seed_demo.py
```

The seed data is synthetic, including the hospital names and locations. It is
for UI development only, not for routing real emergency calls.

Run the test suite with:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Project map and team ownership

| Role | Owns / edits | Coordinate before changing |
|---|---|---|
| 1. Backend and security lead | `main.py`, `solvex/application.py`, `solvex/routes.py`, `solvex/contracts.py`, `solvex/storage.py`, `solvex/realtime.py`, `requirements.txt`, deployment | API request/response shapes and route behavior |
| 2. Dispatcher dashboard | `static/dashboard/` (including the vendored Leaflet files) | API response fields, status values, and WebSocket event names |
| 3. Severity and hospital engine | `solvex/analysis.py`, future `data/hospitals.json`, future `tests/test_analysis.py` | Analysis result shape and thresholds with backend before wiring into alert creation |
| 4. Detection and victim app | `static/victim/`, `detection/` | Use the existing `onCrash(...)` entry point and coordinate alert payload/SMS format with backend |
| 5. Demo, pitch, and QA | `seed_demo.py`, `tests/`, future `docs/demo/` | Synthetic demo data only; test end-to-end flows against the shared API |

### Code layout

```text
main.py                    Stable Uvicorn entry point: exports app
solvex/
  application.py           Creates FastAPI, startup, middleware, and static mounts
  routes.py                HTTP and WebSocket endpoints
  contracts.py             Pydantic request validation and shared API models
  storage.py               MongoDB connection and alert persistence
  realtime.py              WebSocket client hub and broadcasts
  analysis.py              Shared type contract for future analysis implementation
static/
  dashboard/               Dispatcher UI and local Leaflet assets
  victim/                  Phone/simulator UI
detection/                 Detection/offline/SMS work guidance
tests/
  test_api.py              API, WebSocket, and front-end integration tests
seed_demo.py               Inserts synthetic alerts for dashboard development
MongoDB `alert_system`     Local database used by the app
```

Avoid putting all backend behavior back into `main.py`; keep it as the stable
entry point (`uvicorn main:app`). This lets contributors edit their owned
modules without touching each other's work.

## How an alert travels through the code

1. The victim page collects location and crash details. Its **Simulate crash**
   button calls `onCrash(...)`; the page sends a JSON request to `POST /alerts`.
2. FastAPI routes the request to `solvex/routes.py`. `AlertIn` in
   `solvex/contracts.py` validates fields such as latitude, longitude, and
   victim count. Invalid input gets a `422` response.
3. The route creates an ID and asks `solvex/storage.py` to store the alert in
   MongoDB. A stored alert contains its status, input data, and an `analysis`
   object. Analysis is currently empty for live alerts.
4. `solvex/realtime.py` broadcasts `alert_created` over `/ws`. The dashboard
   receives it and adds the alert to the list and map. When the dispatcher
   changes status, `PATCH /alerts/{id}` validates the transition, saves it, and
   broadcasts `alert_updated`.
5. Follow-up victim details use `PATCH /alerts/{id}/details`; the updated
   alert is saved and broadcast in the same way.

`solvex/application.py` assembles these pieces, initializes the MongoDB
connection at startup, and serves both front ends from the same origin.
`main.py` only exports that app for Uvicorn.

## Shared contracts and safe collaboration

- Keep status values to `received`, `dispatched`, `arrived`, and `closed`.
- The existing alert payload is defined by `AlertIn`. Add or change fields in
  `solvex/contracts.py`, then coordinate the change with both front-end owners.
- WebSocket messages use `snapshot`, `alert_created`, and `alert_updated`.
- The analysis result shape is typed in `solvex/analysis.py`: a severity
  (`score`, `level`, `reasons`) and a list of hospital recommendations. The
  functions and actual data are deliberately left for the analysis owner;
  agree on thresholds and verified hospital data before connecting them.
- Do not use the demo hospital records as real recommendations.
- Run `python -m pytest -q` (or the Windows command above) before sharing
  changes. Add focused tests alongside new behavior.
- `seed_demo.py` edits the local database and inserts fake alerts. Do not run
  it against a database used for real data.

## Current API

- `POST /alerts` — create an alert and broadcast it.
- `GET /alerts` and `GET /alerts/{id}` — list or read alerts.
- `PATCH /alerts/{id}` — update status.
- `PATCH /alerts/{id}/details` — merge follow-up victim details.
- `WS /ws` — initial snapshot, then live alert events.
- `GET /health` — health check.

The app now writes new alerts to MongoDB. It does not import, copy, or delete
existing records from `alerts.db`; the SQLite file is left untouched. If you
previously used SQLite, the old records remain in that file and are not shown
in the MongoDB-backed dashboard. MongoDB storage does not require the old
SQLite database.

## Security and phone testing

This prototype currently has no device authentication, request signing, rate
limiting, or alert deduplication. Do not expose it to the public internet or
use it for real emergency dispatch. The backend/security owner should add and
test those controls before any public deployment.

Phone GPS access generally requires HTTPS. Once the backend has appropriate
access controls, a development tunnel can expose a local server; do not share
a public tunnel to this unauthenticated prototype. Use the HTTPS tunnel URL
with `/victim/` on the phone.
