"""HTTP and WebSocket routes for the SolveX API."""

import logging
import time
import uuid

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from solvex.analysis import compute_severity, recommend_hospitals
from solvex.accounts import create_session_token, hash_password, verify_password
from solvex.contracts import (
    AlertIn,
    DetailsUpdate,
    LoginIn,
    ProfileUpdateIn,
    SignupIn,
    StatusUpdate,
)
from solvex.realtime import hub
from solvex.security import Principal, authenticate_request, load_client_keys, require_role
from solvex.storage import (
    create_alert as persist_alert,
    create_user,
    create_user_session,
    delete_user_session,
    get_alert,
    get_alert_user_id,
    get_user_by_username,
    get_user_for_token,
    hit_rate_limit,
    list_hospitals,
    list_alerts,
    merge_alert_data,
    transition_status,
    update_user_responder_profile,
    database_ready,
)

router = APIRouter()
logger = logging.getLogger(__name__)

UserOrDevice = dict[str, str] | Principal | None

ALLOWED_NEXT = {
    "received": {"dispatched", "closed"},
    "dispatched": {"arrived", "closed"},
    "arrived": {"closed"},
    "closed": set(),
}

SWAGGER_DARK = """<style>
  html { background: #0a0f1a; }
  .swagger-ui { filter: invert(88%) hue-rotate(180deg); }
  .swagger-ui .microlight { filter: invert(100%) hue-rotate(180deg); }
  .swagger-ui .topbar { display: none; }
</style>"""


def _public_user(user: dict) -> dict:
    public_user = {
        "id": user["id"],
        "username": user["username"],
        "full_name": user["full_name"],
    }
    for field in ("blood_type", "emergency_contacts"):
        if field in user:
            public_user[field] = user[field]
    return public_user


def _session_token(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, detail={"code": "authentication_required", "message": "Sign in to continue."})
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(401, detail={"code": "authentication_required", "message": "Sign in to continue."})
    return token


def _limit_auth_requests(request: Request, action: str) -> None:
    client_ip = request.client.host if request.client else "unknown"
    retry_after = hit_rate_limit(f"auth:{action}:{client_ip}", 10, 60)
    if retry_after:
        raise HTTPException(
            429,
            detail={"code": "rate_limit_exceeded", "message": "Too many attempts. Try again shortly."},
            headers={"Retry-After": str(retry_after)},
        )


async def require_authenticated_user(
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    token = _session_token(authorization)
    user = await run_in_threadpool(get_user_for_token, token)
    if user is None:
        raise HTTPException(401, detail={"code": "invalid_session", "message": "Your session has expired. Sign in again."})
    return _public_user(user)


async def _authenticate_device_or_user(
    request: Request,
    allowed_roles: tuple[str, ...],
) -> UserOrDevice:
    authorization = request.headers.get("authorization", "")
    if authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        if token:
            user = await run_in_threadpool(get_user_for_token, token)
            if user:
                return {
                    "user_id": user["id"],
                    "username": user["username"],
                    "full_name": user["full_name"],
                }
        raise HTTPException(
            401,
            detail={"code": "invalid_session", "message": "Your session has expired. Sign in again."},
        )
    if not load_client_keys():
        return None
    return await authenticate_request(request, allowed_roles)


async def require_device_or_user(request: Request) -> UserOrDevice:
    return await _authenticate_device_or_user(request, ("device", "gateway"))


async def require_alert_mutator(request: Request) -> UserOrDevice:
    return await _authenticate_device_or_user(request, ("device", "gateway", "operator"))


@router.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/dashboard/")


@router.get("/docs", include_in_schema=False)
async def docs():
    return RedirectResponse("/dashboard/")


@router.get("/api-docs", include_in_schema=False)
async def api_docs():
    page = get_swagger_ui_html(openapi_url="/openapi.json", title="SolveX API reference")
    return HTMLResponse(page.body.decode().replace("</head>", SWAGGER_DARK + "</head>"))


@router.get("/health")
async def health():
    if not await run_in_threadpool(database_ready):
        raise HTTPException(
            503,
            detail={"code": "database_unavailable", "message": "MongoDB is unavailable."},
        )
    return {"ok": True}


@router.post("/auth/signup", status_code=201)
async def signup(payload: SignupIn, request: Request):
    _limit_auth_requests(request, "signup")
    password = payload.password.get_secret_value()
    password_hash = await run_in_threadpool(hash_password, password)
    user = await run_in_threadpool(
        create_user,
        payload.username.lower(),
        payload.full_name,
        password_hash,
        payload.age,
        None
        if payload.blood_type in (None, "unknown")
        else payload.blood_type,
        payload.medical_condition if payload.has_medical_condition else None,
        payload.medical_consent,
        {
            "name": payload.emergency_contact_name,
            "phone": payload.emergency_contact_phone,
            "relation": payload.emergency_contact_relation,
        }
        if payload.emergency_contact_consent
        else None,
        payload.emergency_contact_consent,
    )
    if user is None:
        raise HTTPException(
            409,
            detail={"code": "username_registered", "message": "That username is already taken."},
        )
    token = create_session_token()
    await run_in_threadpool(create_user_session, user["id"], token)
    return {"token": token, "user": user}


@router.post("/auth/login")
async def login(payload: LoginIn, request: Request):
    _limit_auth_requests(request, "login")
    user = await run_in_threadpool(get_user_by_username, payload.username)
    password = payload.password.get_secret_value()
    password_matches = await run_in_threadpool(
        verify_password,
        password,
        user["password_hash"] if user else "",
    )
    if not user or not password_matches:
        raise HTTPException(
            401,
            detail={"code": "invalid_credentials", "message": "Username or password is incorrect."},
        )
    token = create_session_token()
    await run_in_threadpool(create_user_session, user["id"], token)
    return {"token": token, "user": _public_user(user)}


@router.get("/auth/me")
async def current_user(user: dict[str, str] = Depends(require_authenticated_user)):
    return user


@router.patch("/auth/profile")
async def update_responder_profile(
    payload: ProfileUpdateIn,
    user: dict[str, str] = Depends(require_authenticated_user),
):
    profile = await run_in_threadpool(
        update_user_responder_profile,
        user["id"],
        None if payload.blood_type == "unknown" else payload.blood_type,
        payload.medical_consent,
        {
            "name": payload.emergency_contact_name,
            "phone": payload.emergency_contact_phone,
            "relation": payload.emergency_contact_relation,
        }
        if payload.emergency_contact_consent
        else None,
        payload.emergency_contact_consent,
    )
    return _public_user(profile)


@router.post("/auth/logout", status_code=204)
async def logout(authorization: str | None = Header(default=None)):
    token = _session_token(authorization)
    await run_in_threadpool(delete_user_session, token)
    return Response(status_code=204)


@router.post(
    "/alerts",
    status_code=201,
)
async def create_alert(
    payload: AlertIn,
    response: Response,
    principal: UserOrDevice = Depends(require_device_or_user),
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=128
    ),
):
    alert_id = uuid.uuid4().hex[:8]
    alert_data = payload.model_dump(mode="json")
    analysis = {
        "severity": compute_severity(alert_data),
        "hospitals": await run_in_threadpool(recommend_hospitals, alert_data),
    }
    result, alert = await run_in_threadpool(
        persist_alert,
        alert_id,
        time.time(),
        payload.model_dump_json(),
        analysis,
        idempotency_key,
        principal["user_id"] if isinstance(principal, dict) else None,
    )
    if result == "idempotent":
        response.status_code = 200
        return alert
    if result == "idempotency_conflict":
        raise HTTPException(
            409,
            detail={"code": "idempotency_key_reused", "message": "This key was already used for a different alert."},
        )
    if result == "duplicate_device":
        raise HTTPException(
            409,
            detail={
                "code": "recent_device_alert",
                "message": "This device already sent an alert in the last 30 seconds.",
                "alert_id": alert["id"],
            },
        )
    await hub.broadcast({"type": "alert_created", "alert": alert})
    return alert


@router.get("/alerts")
async def alerts():
    return await run_in_threadpool(list_alerts)


@router.get("/hospitals")
async def hospitals():
    return await run_in_threadpool(list_hospitals)


@router.get("/alerts/{alert_id}")
async def alert_detail(alert_id: str):
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.patch(
    "/alerts/{alert_id}",
    dependencies=[Depends(require_role("operator"))],
)
async def update_status(alert_id: str, body: StatusUpdate):
    alert, current_status = await run_in_threadpool(
        transition_status, alert_id, body.status, ALLOWED_NEXT
    )
    if alert is None:
        if current_status is None:
            raise HTTPException(404, "Alert not found")
        raise HTTPException(409, f"Cannot go from '{current_status}' to '{body.status}'")
    await hub.broadcast({"type": "alert_updated", "alert": alert})
    return alert


@router.patch(
    "/alerts/{alert_id}/details",
)
async def update_details(
    alert_id: str,
    body: DetailsUpdate,
    principal: UserOrDevice = Depends(require_alert_mutator),
):
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    if isinstance(principal, dict):
        owner_id = await run_in_threadpool(get_alert_user_id, alert_id)
        if owner_id != principal["user_id"]:
            raise HTTPException(403, "You can only update details for your own alerts.")
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "No details provided")
    updated_data = {**alert["data"], **changes}
    analysis = {
        "severity": compute_severity(updated_data),
        "hospitals": await run_in_threadpool(recommend_hospitals, updated_data),
    }
    alert = await run_in_threadpool(merge_alert_data, alert_id, changes, analysis)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    await hub.broadcast({"type": "alert_updated", "alert": alert})
    return alert


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    try:
        await hub.connect(ws)
        snapshot = await run_in_threadpool(list_alerts)
        await ws.send_json({"type": "snapshot", "alerts": snapshot})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        logger.exception("Unexpected WebSocket failure")
        hub.disconnect(ws)
        try:
            await ws.close(code=1011, reason="Unexpected server error")
        except Exception:
            logger.debug("WebSocket was already closed after an unexpected failure")
