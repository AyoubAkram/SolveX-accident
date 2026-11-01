# SolveX

SolveX is an early prototype for sending vehicle-crash alerts from a phone to a
dispatcher dashboard. This repository connects the API, MongoDB storage,
victim page, dashboard, and a browser-based sensor detector. It is an
experimental prototype, not a certified crash detector or an emergency
dispatch service.

This project was built as a 3-day hackathon prototype to demonstrate a
complete end-to-end emergency alert flow, from victim detection through
hospital assignment and dashboard review.

## Screenshots

These screenshots show the main victim flow and the dispatcher experience used
for demo validation and project presentations.

<div align="center">
  <img src="docs/screenshots/mobile-login.png" alt="SolveX mobile login" width="220" />
  <img src="docs/screenshots/mobile-crash-detected.png" alt="SolveX crash detected" width="220" />
  <img src="docs/screenshots/mobile-alert-details.png" alt="SolveX emergency alert details" width="220" />
</div>

<div align="center">
  <img src="docs/screenshots/mobile-detection-settings.png" alt="SolveX detection settings" width="260" />
  <img src="docs/screenshots/dispatch-dashboard.png" alt="SolveX dispatch dashboard" width="420" />
  <img src="docs/screenshots/hospital-alerts.png" alt="SolveX hospital alerts" width="420" />
</div>

## Run locally on Windows

Start the MongoDB Community Server Windows service, then run these commands in
PowerShell from the project folder. They use the virtual environment directly,
so PowerShell script activation is not required:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
((Get-Content .env) -replace '^SOLVEX_CLIENT_KEYS=.*$', 'SOLVEX_CLIENT_KEYS=') | Set-Content -Encoding utf8 .env
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
mongosh "mongodb://localhost:27017/alert_system" .\db\init.js
$env:SOLVEX_CLIENT_KEYS = ""
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --env-file .env --host 127.0.0.1 --port 8000
```

The local `.env` command above disables request authentication so the browser
can send demo alerts. Keep this API bound to `127.0.0.1`; do not use this
setting for a public deployment.

The MongoDB setup command creates or updates the collections, validators, and
indexes. The API defaults to
`mongodb://localhost:27017/alert_system`; set `SOLVEX_MONGODB_URI` in your
environment or `.env` to use another MongoDB URI. The server verifies MongoDB
at startup and exits with an error if it cannot connect.
The initializer also upserts the 20 hospital records in `db/init.js` by name,
so rerunning it does not create duplicates. Their coordinates and capability
labels were supplied for this project and are explicitly marked
`verification_status: "unverified"`. Confirm them with authoritative sources
before using them for operational decisions. Hospital recommendations include
only records marked `verification_status: "verified"`.
All seeded records are currently unverified, so the correct live result is an
empty recommendation list until a trusted operator verifies records.

Keep the server terminal open. Open these URLs:

- Dispatcher dashboard: <http://127.0.0.1:8000/dashboard/>
- Victim app: <http://127.0.0.1:8000/victim/?countdown=3>
- Unified victim and crash detector: <http://127.0.0.1:8000/victim/>
- API reference: <http://127.0.0.1:8000/api-docs>
- Health check: <http://127.0.0.1:8000/health>

On the local victim page, use **Simulate crash (test)** to create a clearly
marked synthetic alert at your current GPS location. Allow browser location
access when prompted. The button stays visible elsewhere but only sends a test
alert on localhost.

The root URL redirects to the dashboard. `/docs` also redirects to the
dashboard; use `/api-docs` for the Swagger API reference.

## Expo mobile app

A native Expo version of the victim/crash alert flow is in [`mobile/`](./mobile/).
See its [setup guide](./mobile/README.md) for running on Android or iPhone and
connecting it to the local API over your private Wi-Fi network.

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
| 3. Severity and hospital engine | `solvex/analysis.py`, future `data/hospitals.json`, future `tests/test_analysis.py` | Coordinate severity thresholds with backend; verify hospital data before operational use |
| 4. Detection and victim app | `static/victim/` | Coordinate detector payload/SMS format with backend |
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
  analysis.py              Prototype severity scoring and hospital recommendation helpers
static/
  dashboard/               Dispatcher UI and local Leaflet assets
  victim/                  Unified phone, simulator, sensor detector, and countdown
tests/
  test_api.py              API, WebSocket, and front-end integration tests
seed_demo.py               Inserts synthetic alerts for dashboard development
MongoDB `alert_system`     Local database used by the app
```

Avoid putting all backend behavior back into `main.py`; keep it as the stable
entry point (`uvicorn main:app`). This lets contributors edit their owned
modules without touching each other's work.

## How an alert travels through the code

1. `/victim/` is the unified page; `/motion-detector/` and `/detection/` are
   compatibility aliases to that same page. It combines the victim
   alert/countdown flow with detector controls,
   live sensor readings, GPS speed, configurable impact/speed thresholds,
   demo mode, driving mode, and CSV sensor logging. A confirmed sensor event
   uses the victim countdown and sends to `POST /alerts`. A 4 g impact is a
   candidate; it must also have a qualifying speed drop, be in Demo mode, or
   reach the 6.2 g severe-impact fallback.
2. FastAPI routes the request to `solvex/routes.py`. `AlertIn` in
   `solvex/contracts.py` validates fields such as latitude, longitude, and
   victim count. Invalid input gets a `422` response.
3. The route creates an ID and asks `solvex/storage.py` to store the alert in
   MongoDB. `compute_severity()` estimates a score using impact, speed change,
   rollover, victim count, and any reported consciousness or bleeding details.
4. `solvex/realtime.py` broadcasts `alert_created` over `/ws`. The dashboard
   receives it and adds the alert to the list and map. When the dispatcher
   changes status, `PATCH /alerts/{id}` validates the transition, saves it, and
   broadcasts `alert_updated`.
5. Follow-up victim details use `PATCH /alerts/{id}/details`; the updated
   alert and severity estimate are saved and broadcast in the same way.

The score and sensor confidence are uncalibrated prototype estimates, not a
medical diagnosis or proof that a crash occurred. The sensor detector requests
permission and requires a secure browser context (HTTPS or localhost). If GPS
speed is unavailable, the detector can only confirm at its severe-impact
threshold; the alert records that lower confidence. The phone must keep the
unified victim page open while monitoring for browser motion events. Once it
confirms a crash, the countdown appears on the same page; keep it open until
the alert is sent or cancelled. Browser motion data does not currently determine
rollover, so that value is reported as unknown for sensor alerts rather than as
a confirmed “no rollover.”

The victim detector currently uses a fast, experimental profile: 2.5 g
candidate impact, 4.5 g severe impact, 15 km/h minimum speed drop, 500 ms
confirmation, and a 3-second cancel countdown. These thresholds have not been
validated across phones, mounts, or driving conditions and can cause false
alarms or miss crashes. Do not rely on this prototype for emergency response.

`solvex/application.py` assembles these pieces, initializes the MongoDB
connection at startup, and serves both front ends from the same origin.
`main.py` only exports that app for Uvicorn.

### Connecting a Cloudflare-hosted static page to the API

A `workers.dev` static page does not run this Python/FastAPI application. The
reported `404` for `POST /alerts` means the request reached the static site
host, but that host has no `/alerts` API route. Deploy the FastAPI app and
MongoDB separately. Production pages are configured to call the Render API;
if your API uses a different HTTPS origin, update
`window.SOLVEX_API_BASE_URL` in `static/shared/api-config.js` and redeploy the
complete `static/` directory, including `shared/api-config.js`. Local
same-origin development is preserved.

For a hackathon deployment, this repository includes a Render Blueprint in
`render.yaml`. Push the repository to GitHub, create a Render Blueprint from
it, and provide these values when prompted:

1. `SOLVEX_MONGODB_URI`: a MongoDB Atlas connection URI (usually starts with
   `mongodb+srv://`) for a database the API can reach. The local development
   value `mongodb://localhost:27017/alert_system` will not work on Render:
   `localhost` there is the Render service itself, not your computer. Configure
   Atlas network access for the API host; do not expose database credentials
   in frontend files or commit them to the repository.
2. `SOLVEX_ALLOWED_ORIGINS`: the exact Worker origin, e.g.
   `https://YOUR-WORKER.workers.dev` (no path or trailing slash).
3. After Render deploys, open its service URL plus `/health` and confirm it
   returns `{"ok":true}`.
4. The production static pages are configured to use
   `https://solvex-api.onrender.com` automatically (local pages keep using
   their own origin). If Render assigns a different service URL, update the
   production URL in `static/shared/api-config.js` to match, then redeploy the
   complete `static/` directory to the Worker. The API must be deployed and
   healthy before the Worker can submit alerts.

The Render free plan may sleep when idle, so the first request can be delayed.
For a short hackathon demo, leave `SOLVEX_CLIENT_KEYS` unset so the static
browser pages can post alerts. This leaves mutation endpoints publicly
accessible; use only synthetic demo data and do not treat CORS as
authentication. Never use this setup for real emergency traffic. A public
deployment with real users needs a trusted authenticated proxy or a proper
user/device authentication flow; putting signing secrets in browser JavaScript
is not safe.

## Security configuration and deployment limits

Without `SOLVEX_CLIENT_KEYS`, mutation authentication is disabled and the
server logs a warning. This is for local development only. Set
`SOLVEX_ALLOWED_ORIGINS` to a comma-separated list of trusted origins instead
of `*` before deployment. `SOLVEX_CLIENT_KEYS` is a JSON object mapping client
IDs to unique random secrets (at least 32 bytes, encoded as hex) and roles:

```text
SOLVEX_CLIENT_KEYS={"phone-1":{"secret":"<64-or-more-hex-characters>","role":"device"},"operator-1":{"secret":"<64-or-more-hex-characters>","role":"operator"}}
```

Never put these secrets in browser JavaScript or commit real keys. Configured
keys strictly authenticate `POST /alerts` and `POST /api/send-sms` as `device`
or `gateway`,
`PATCH /alerts/{id}/details` as `device`, `gateway`, or `operator`, and
`PATCH /alerts/{id}` as `operator`. The static victim and dashboard pages and the Expo app do not implement HMAC
signing, so configuring keys requires a trusted backend or client-auth
integration before those apps can submit mutations.
Read endpoints and `/ws` are not authenticated, and the WebSocket has no
connection limit; do not expose this service publicly.
Hospital inbox endpoints use separate per-hospital access codes and an
HttpOnly, SameSite session cookie; `/ws/hospital` requires that session and
streams only the matching hospital's assigned alerts.
For a hospital dashboard hosted on a different origin, set
`SOLVEX_ALLOWED_ORIGINS` to that exact HTTPS origin (for example,
`https://your-worker.workers.dev`). Wildcard origins are intentionally rejected
for cross-origin hospital requests.

Requests use HMAC-SHA256 over the uppercase method, request path (including
query string), Unix timestamp, nonce, `Idempotency-Key` value, and SHA-256
digest of the exact request body, joined by newlines. Headers are
`X-SolveX-Key-Id`, `X-SolveX-Timestamp`, `X-SolveX-Nonce`, and
`X-SolveX-Signature`. Signature age and per-role request limits can be set with
`SOLVEX_SIGNATURE_MAX_AGE_SECONDS` and `SOLVEX_{DEVICE,OPERATOR,GATEWAY}_RATE_LIMIT_PER_MINUTE`.
Rate limits and replay nonces are held in process memory; they are not shared
across multiple workers or restarts. Device-alert deduplication is also
single-process for its check-and-insert operation. Do not treat these MVP
controls as production-grade abuse prevention.

The API persists idempotency keys and returns the original alert for an
identical retry; reusing a key with a different payload returns `409`.
Otherwise, a device that submits another alert within 30 seconds receives
`409`. These safeguards help with client retries but are not a substitute for
operational alert validation.

Hospital recommendations query MongoDB's geospatial index and exclude every
record not marked verified. The straight-line distance and estimated travel
time are not road-routing estimates. Confirm hospital information and verify
it through an authoritative process before any operational use.

The victim page and Expo app request an SMS notification after storing an
alert. The API selects the nearest verified hospital with available or limited
availability by driving route, then sends the case ID, severity, victim
details, coordinates, and a map link through Twilio immediately as a backup to
the hospital dashboard. This backup is sent regardless of dashboard
acknowledgement; the acknowledgement records that staff opened the case. If the
road-routing provider is unavailable, the API assigns the nearest eligible
hospital by straight-line distance and marks that routing fallback in the
dashboard and SMS. SMS is disabled by default; configure `SOLVEX_SMS_ENABLED=true`,
`TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_FROM_NUMBER` in the
server environment to enable it. Never put provider credentials in browser
code or commit them. Twilio acceptance is not confirmation of delivery.
Seeded hospital records are synthetic and unverified, so they cannot receive
real alerts until replaced with accurate records and verified by a trusted
operator. Local demo mode is the exception for simulated alerts. A verified
hospital can receive dashboard cases without an SMS number; a valid E.164 phone
number is required for its SMS backup.
When Twilio rejects a message, the API response and hospital inbox show its
provider error code (not the provider response body); use that code to diagnose
account, sender-number, or recipient restrictions in Twilio.
The hospital inbox is available at <http://127.0.0.1:8000/hospital/>. Local
front ends hosted on another port use the API on port `8000`; hospital sessions
allow loopback-only HTTP cross-origin requests for local development. The inbox
only shows alerts assigned to the signed-in hospital. Configure
`SOLVEX_HOSPITAL_ACCESS_CODES` as a JSON object mapping each exact verified
hospital name to a unique random access code of at least 32 characters. Keep
these codes private and do not commit them. Hospital sessions expire after
eight hours and are held in process memory; this MVP requires one API worker
and hospital staff must sign in again after a server restart.
For local presentation only, set `SOLVEX_HOSPITAL_DEMO_MODE=true` to enable
the shared hospital sign-in code `demo123` (or override it with
`SOLVEX_HOSPITAL_DEMO_CODE`). It works only for requests coming directly from
localhost. In demo mode, simulated alerts can be assigned to the closest
hospital dashboard even when hospital records are unverified. In this mode,
simulated alerts also attempt SMS when a valid hospital number and provider
credentials are configured. Real alerts still require a verified, available
hospital. Demo mode is disabled by default and should remain disabled on public
deployments.
`solvex/sms.py` separately parses SMS-formatted alert text. Hosting only the
static front end on Cloudflare Workers (`workers.dev`) does not host this
Python/FastAPI API; the API and MongoDB need separate compatible hosting.
This project is not monitored, safety-certified, or suitable for real
emergency calls. Keep it on localhost until authentication, deployment,
monitoring, data verification, and emergency-response procedures are
independently reviewed.

## Shared contracts and safe collaboration

- Keep status values to `received`, `dispatched`, `arrived`, and `closed`.
- The existing alert payload is defined by `AlertIn`. Add or change fields in
  `solvex/contracts.py`, then coordinate the change with both front-end owners.
- WebSocket messages use `snapshot`, `alert_created`, and `alert_updated`.
- `solvex/analysis.py` computes a basic prototype severity estimate
  (`score`, `level`, `reasons`). Hospital recommendations query only nearby
  records marked verified; currently the seeded records are all unverified.
  - `GET /hospitals` lists every database hospital on the dashboard map. Unverified
    locations are shown with a separate marker and must not be used as
    operational recommendations.
- Run `python -m pytest -q` (or the Windows command above) before sharing
  changes. Add focused tests alongside new behavior.
- `seed_demo.py` edits the local database and inserts fake alerts. Do not run
  it against a database used for real data.

## Current API

- `POST /alerts` — create an alert and broadcast it.
- `GET /alerts` and `GET /alerts/{id}` — list or read alerts.
- `GET /hospitals` — list all hospital map locations and verification status.
- `POST /api/send-sms` — for a stored alert, choose the nearest eligible
  hospital by driving route, put the case in that hospital's inbox, and try an
  immediate Twilio SMS backup. Retrying a failed or pending SMS preserves the
  original hospital assignment instead of routing the case again.
- `POST /api/hospital/login`, `GET /api/hospital/alerts`, and
  `POST /api/hospital/alerts/{id}/ack` — hospital-scoped sign-in, inbox, and
  acknowledgement. `WS /ws/hospital` streams only that hospital's assigned
  alerts.
- `PATCH /alerts/{id}` — update status.
- `PATCH /alerts/{id}/details` — merge follow-up victim details.
- `WS /ws` — initial snapshot, then live alert events.
- `GET /health` — health check.
- `GET /openapi.json` — OpenAPI schema.

The app now writes new alerts to MongoDB. It does not import, copy, or delete
existing records from `alerts.db`; the SQLite file is left untouched. If you
previously used SQLite, the old records remain in that file and are not shown
in the MongoDB-backed dashboard. MongoDB storage does not require the old
SQLite database.

## Security and phone testing

Phone GPS access generally requires HTTPS. Do not expose this prototype through
a public tunnel or use it for real emergency dispatch. See
[Security configuration and deployment limits](#security-configuration-and-deployment-limits)
before configuring a trusted development environment.
