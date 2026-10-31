"""HTTP and WebSocket routes for the SolveX API."""

import asyncio
import ipaddress
import logging
import math
import os
import re
import time
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from pymongo.errors import PyMongoError

from solvex.accounts import create_session_token, hash_password, verify_password
from solvex.contracts import (
    AlertIn,
    DetailsUpdate,
    HospitalLoginIn,
    HospitalSmsRequest,
    LoginIn,
    ProfileUpdateIn,
    SignupIn,
    StatusUpdate,
)
from solvex.analysis import compute_severity, recommend_hospitals
from solvex.hospital_auth import (
    SESSION_COOKIE,
    SESSION_SECONDS,
    create_hospital_session,
    delete_hospital_session,
    get_hospital_for_session,
    hospital_demo_mode_enabled,
    is_hospital_demo_session,
    verify_hospital_access_code,
    verify_hospital_demo_code,
)
from solvex.realtime import hub
from solvex.routing import RouteUnavailable, nearest_hospital_route
from solvex.security import require_role
from solvex.sms_gateway import claim_sms_attempt, mark_sms_delivered, send_twilio_sms
from solvex.storage import (
    create_alert as persist_alert,
    get_alert,
    get_hospital_alert_for_alert,
    list_hospitals,
    list_alerts,
    list_hospital_alerts,
    create_hospital_alert,
    acknowledge_hospital_alert,
    update_hospital_sms_status,
    set_alert_hospital_name,
    merge_alert_data,
    transition_status,
    database_ready,
    hit_rate_limit,
    create_user,
    create_user_session,
    delete_user_session,
    get_alert_user_id,
    get_user_by_id,
    get_user_by_username,
    get_user_for_token,
    update_user_responder_profile,
)

router = APIRouter()
logger = logging.getLogger(__name__)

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


def _request_bearer_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization")
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token.strip():
        raise HTTPException(401, "A valid bearer token is required.")
    return token.strip()


async def _account_user_for_request(request: Request, required: bool = True) -> tuple[str | None, dict | None]:
    token = _request_bearer_token(request)
    if token is None:
        if required:
            raise HTTPException(401, "Sign in is required.")
        return None, None
    user = await run_in_threadpool(get_user_for_token, token)
    if user is None:
        raise HTTPException(401, "Your session is invalid or has expired.")
    return token, user


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/auth/signup", status_code=201)
async def signup(payload: SignupIn, request: Request):
    retry_after = hit_rate_limit(f"account-signup:{_client_ip(request)}", limit=10, window_seconds=60)
    if retry_after:
        raise HTTPException(429, "Too many signup attempts.", headers={"Retry-After": str(retry_after)})

    username = payload.username.lower()
    emergency_contact = (
        {
            "name": payload.emergency_contact_name,
            "phone": payload.emergency_contact_phone,
            "relation": payload.emergency_contact_relation,
        }
        if payload.emergency_contact_consent
        else None
    )
    user = await run_in_threadpool(
        create_user,
        username,
        payload.full_name,
        await run_in_threadpool(hash_password, payload.password.get_secret_value()),
        payload.age,
        payload.blood_type,
        payload.medical_condition if payload.has_medical_condition else None,
        payload.medical_consent,
        emergency_contact,
        payload.emergency_contact_consent,
    )
    if user is None:
        raise HTTPException(409, "That username is already registered.")
    token = create_session_token()
    await run_in_threadpool(create_user_session, user["id"], token)
    return {"token": token, "user": user}


@router.post("/auth/login")
async def login(payload: LoginIn, request: Request):
    retry_after = hit_rate_limit(f"account-login:{_client_ip(request)}", limit=10, window_seconds=60)
    if retry_after:
        raise HTTPException(429, "Too many login attempts.", headers={"Retry-After": str(retry_after)})

    user_record = await run_in_threadpool(get_user_by_username, payload.username.lower())
    if user_record is None or not await run_in_threadpool(
        verify_password,
        payload.password.get_secret_value(),
        user_record.get("password_hash"),
    ):
        raise HTTPException(401, "Incorrect username or password.")
    user = await run_in_threadpool(get_user_by_id, user_record["id"])
    if user is None:
        raise HTTPException(401, "Incorrect username or password.")
    token = create_session_token()
    await run_in_threadpool(create_user_session, user["id"], token)
    return {"token": token, "user": user}


@router.get("/auth/me")
async def current_account(request: Request):
    _, user = await _account_user_for_request(request)
    return user


@router.post("/auth/logout", status_code=204)
async def logout(request: Request):
    token, _ = await _account_user_for_request(request)
    await run_in_threadpool(delete_user_session, token)
    return Response(status_code=204)


@router.patch("/auth/profile")
async def update_profile(payload: ProfileUpdateIn, request: Request):
    _, user = await _account_user_for_request(request)
    emergency_contact = (
        {
            "name": payload.emergency_contact_name,
            "phone": payload.emergency_contact_phone,
            "relation": payload.emergency_contact_relation,
        }
        if payload.emergency_contact_consent
        else None
    )
    return await run_in_threadpool(
        update_user_responder_profile,
        user["id"],
        payload.blood_type,
        payload.medical_consent,
        emergency_contact,
        payload.emergency_contact_consent,
    )


@router.post(
    "/alerts",
    status_code=201,
    dependencies=[Depends(require_role("device", "gateway"))],
)
async def create_alert(
    payload: AlertIn,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=128
    ),
):
    _, account_user = await _account_user_for_request(request, required=False)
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
        account_user["id"] if account_user else None,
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
    if payload.source != "simulated" or hospital_demo_mode_enabled():
        background_tasks.add_task(_background_hospital_dispatch, alert["id"])
    return alert


@router.get("/alerts")
async def alerts():
    return await run_in_threadpool(list_alerts)


@router.get("/hospitals")
async def hospitals():
    return await run_in_threadpool(list_hospitals)


@router.get("/routing/nearest-hospital")
async def road_route_to_nearest_hospital(
    request: Request,
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
):
    client_ip = request.client.host if request.client else "unknown"
    retry_after = hit_rate_limit(f"routing:{client_ip}", limit=30, window_seconds=60)
    if retry_after:
        raise HTTPException(429, "Too many routing requests.", headers={"Retry-After": str(retry_after)})
    try:
        hospitals = await run_in_threadpool(list_hospitals)
        return await nearest_hospital_route(lat, lng, hospitals)
    except RouteUnavailable as exc:
        logger.warning("Road route unavailable: %s", exc)
        raise HTTPException(502, "Road route unavailable from the configured routing provider.") from exc


@router.post(
    "/api/send-sms",
    dependencies=[Depends(require_role("device", "gateway"))],
)
async def send_hospital_sms(payload: HospitalSmsRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    retry_after = hit_rate_limit(f"sms:{client_ip}", limit=30, window_seconds=60)
    if retry_after:
        raise HTTPException(
            429,
            "Too many hospital SMS attempts.",
            headers={"Retry-After": str(retry_after)},
        )

    alert = await run_in_threadpool(get_alert, payload.alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")

    if alert["data"].get("source") == "simulated" and not hospital_demo_mode_enabled():
        return {"ok": True, "skipped": True, "reason": "Simulation alerts do not contact hospitals."}

    return await _dispatch_hospital_alert(payload.alert_id)


async def _background_hospital_dispatch(alert_id: str) -> None:
    try:
        await _dispatch_hospital_alert(alert_id)
    except (HTTPException, PyMongoError, RuntimeError, ValueError):
        logger.exception("Could not dispatch alert %s to a hospital.", alert_id)


async def _dispatch_hospital_alert(alert_id: str) -> dict:
    delivery = await run_in_threadpool(get_hospital_alert_for_alert, alert_id)
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    if delivery is not None and delivery["sms_status"] == "accepted":
        return {
            "ok": True,
            "hospital": delivery["hospital_name"],
            "distance_km": delivery["distance_km"],
            "alert_id": alert_id,
            "sms_status": delivery["sms_status"],
            **({"sms_error": delivery["sms_error"]} if delivery.get("sms_error") else {}),
            "route_type": delivery["route_type"],
        }
    if alert["data"].get("source") == "simulated":
        if not hospital_demo_mode_enabled():
            return {"ok": True, "skipped": True, "reason": "Simulation alerts do not contact hospitals."}
        return await _assign_demo_simulated_alert(alert, delivery)

    hospitals = await run_in_threadpool(list_hospitals)
    created = False
    if delivery is None:
        eligible_hospitals = [
            hospital
            for hospital in hospitals
            if hospital["verification_status"] == "verified"
            and hospital["availability_status"] in {"available", "limited"}
            and math.isfinite(float(hospital["lat"]))
            and math.isfinite(float(hospital["lng"]))
        ]
        if not eligible_hospitals:
            logger.warning("No verified, available hospital with a valid location is configured for alert %s.", alert_id)
            return {
                "ok": False,
                "alert_id": alert_id,
                "sms_status": "unavailable",
                "reason": "No verified, available hospital with a valid location is configured.",
            }

        latitude = float(alert["data"]["lat"])
        longitude = float(alert["data"]["lng"])
        route_type = "road"
        try:
            route = await nearest_hospital_route(latitude, longitude, eligible_hospitals)
        except RouteUnavailable as exc:
            logger.warning(
                "Road routing unavailable for alert %s; selecting hospital by straight-line distance: %s",
                alert_id,
                exc,
            )
            route_type = "straight_line_fallback"
            route = _nearest_hospital_straight_line(latitude, longitude, eligible_hospitals)

        hospital_name = route["hospital"]["name"]
        if not any(candidate["name"] == hospital_name for candidate in eligible_hospitals):
            raise HTTPException(502, "The routing service selected an unknown hospital.")
        created, delivery = await run_in_threadpool(
            create_hospital_alert,
            alert_id,
            hospital_name,
            alert["received_at"],
            route["distance_km"],
            route_type,
        )

    assigned_alert = await run_in_threadpool(
        set_alert_hospital_name,
        alert_id,
        delivery["hospital_name"],
    )
    if assigned_alert is None:
        raise RuntimeError(f"Assigned hospital alert {alert_id} was not found.")
    alert = assigned_alert
    if created:
        await hub.send_hospital(
            delivery["hospital_name"],
            {"type": "hospital_alert_created", "item": {"delivery": delivery, "alert": alert}},
        )

    hospital = next(
        (candidate for candidate in hospitals if candidate["name"] == delivery["hospital_name"]),
        None,
    )
    delivery, sms_status = await _attempt_hospital_sms(alert, delivery, hospital)
    return {
        "ok": sms_status == "accepted",
        "hospital": delivery["hospital_name"],
        "distance_km": delivery["distance_km"],
        "alert_id": alert_id,
        "sms_status": sms_status,
        **({"sms_error": delivery["sms_error"]} if delivery.get("sms_error") else {}),
        "route_type": delivery["route_type"],
    }


async def _attempt_hospital_sms(
    alert: dict,
    delivery: dict,
    hospital: dict | None,
) -> tuple[dict, str]:
    alert_id = alert["id"]
    sms_status = "unavailable"
    sms_error = None
    if hospital is None or not re.fullmatch(r"\+[1-9]\d{7,14}", hospital.get("phone") or ""):
        sms_error = "The assigned hospital has no valid SMS phone number configured."
        logger.warning("%s (alert %s).", sms_error, alert_id)
    else:
        cooldown_result = claim_sms_attempt(alert_id, hospital["phone"])
        if cooldown_result == "claimed":
            try:
                await run_in_threadpool(
                    send_twilio_sms,
                    hospital["phone"],
                    _hospital_sms_message(
                        alert,
                        hospital,
                        {
                            "distance_km": delivery["distance_km"],
                            "route_type": delivery["route_type"],
                        },
                    ),
                )
                mark_sms_delivered(alert_id)
                sms_status = "accepted"
            except HTTPException as exc:
                sms_error = (
                    exc.detail
                    if isinstance(exc.detail, str)
                    else "The SMS provider rejected the request."
                )
                logger.warning("SMS backup failed for alert %s: %s", alert_id, sms_error)
                sms_status = "failed"
        else:
            sms_status = "accepted" if cooldown_result == "delivered" else "pending"

    updated_delivery = await run_in_threadpool(
        update_hospital_sms_status,
        alert_id,
        delivery["hospital_name"],
        sms_status,
        sms_error,
    )
    await hub.send_hospital(
        delivery["hospital_name"],
        {"type": "hospital_alert_updated", "delivery": updated_delivery},
    )
    return updated_delivery, sms_status


async def _assign_demo_simulated_alert(alert: dict, delivery: dict | None) -> dict:
    alert_id = alert["id"]
    hospitals = await run_in_threadpool(list_hospitals)
    created = False
    if delivery is None:
        candidates = [
            hospital
            for hospital in hospitals
            if hospital["availability_status"] != "unavailable"
            and math.isfinite(float(hospital["lat"]))
            and math.isfinite(float(hospital["lng"]))
        ]
        if not candidates:
            return {
                "ok": False,
                "alert_id": alert_id,
                "sms_status": "unavailable",
                "reason": "No hospital with a valid location is configured for the local demo.",
            }

        latitude = float(alert["data"]["lat"])
        longitude = float(alert["data"]["lng"])
        route_type = "road"
        try:
            route = await nearest_hospital_route(latitude, longitude, candidates)
        except RouteUnavailable as exc:
            logger.warning(
                "Road routing unavailable for demo alert %s; selecting by straight-line distance: %s",
                alert_id,
                exc,
            )
            route_type = "straight_line_fallback"
            route = _nearest_hospital_straight_line(latitude, longitude, candidates)

        hospital_name = route["hospital"]["name"]
        if not any(candidate["name"] == hospital_name for candidate in candidates):
            raise HTTPException(502, "The routing service selected an unknown hospital.")
        created, delivery = await run_in_threadpool(
            create_hospital_alert,
            alert_id,
            hospital_name,
            alert["received_at"],
            route["distance_km"],
            route_type,
        )

    assigned_alert = await run_in_threadpool(
        set_alert_hospital_name,
        alert_id,
        delivery["hospital_name"],
    )
    if assigned_alert is None:
        raise RuntimeError(f"Assigned demo hospital alert {alert_id} was not found.")
    if created:
        await hub.send_hospital(
            delivery["hospital_name"],
            {"type": "hospital_alert_created", "item": {"delivery": delivery, "alert": assigned_alert}},
        )
    hospital = next(
        (candidate for candidate in hospitals if candidate["name"] == delivery["hospital_name"]),
        None,
    )
    delivery, sms_status = await _attempt_hospital_sms(assigned_alert, delivery, hospital)
    return {
        "ok": sms_status == "accepted",
        "hospital": delivery["hospital_name"],
        "distance_km": delivery["distance_km"],
        "alert_id": alert_id,
        "sms_status": sms_status,
        **({"sms_error": delivery["sms_error"]} if delivery.get("sms_error") else {}),
        "route_type": delivery["route_type"],
    }


def _nearest_hospital_straight_line(lat: float, lng: float, hospitals: list[dict]) -> dict:
    def distance(hospital: dict) -> float:
        lat1, lat2 = math.radians(lat), math.radians(float(hospital["lat"]))
        delta_lat = lat2 - lat1
        delta_lng = math.radians(float(hospital["lng"]) - lng)
        value = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
        return 6371 * 2 * math.asin(math.sqrt(value))

    hospital = min(hospitals, key=distance)
    return {
        "hospital": {"name": hospital["name"]},
        "distance_km": round(distance(hospital), 1),
    }


def _hospital_sms_message(alert: dict, hospital: dict, route: dict) -> str:
    data = alert["data"]
    severity = alert.get("analysis", {}).get("severity", {})
    severity_text = (
        f"{severity['level'].upper()} ({severity['score']}/100)"
        if severity.get("level") and severity.get("score") is not None
        else "unavailable"
    )
    conscious_value = data.get("conscious")
    conscious = "yes" if conscious_value is True else "no" if conscious_value is False else "unknown"
    bleeding_value = data.get("bleeding")
    bleeding = "yes" if bleeding_value is True else "no" if bleeding_value is False else "unknown"
    latitude, longitude = float(data["lat"]), float(data["lng"])
    route_label = "estimated straight-line" if route.get("route_type") == "straight_line_fallback" else "by road"
    return (
        f"SolveX ACCIDENT CASE {alert['id']}. Severity: {severity_text}. "
        f"Victims: {data.get('victims', 1)}; conscious: {conscious}; bleeding: {bleeding}. "
        f"Location: {latitude:.5f},{longitude:.5f} "
        f"https://maps.google.com/?q={latitude},{longitude}. "
        f"Nearest hospital: {hospital['name']} ({route['distance_km']:.1f} km {route_label}). "
        "Please assess and dispatch assistance."
    )


def _hospital_session(request: Request) -> str:
    _require_hospital_origin(request)
    hospital_name = get_hospital_for_session(request.cookies.get(SESSION_COOKIE))
    if not hospital_name:
        raise HTTPException(401, "Hospital sign-in is required.")
    return hospital_name


def _require_hospital_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return False
    parsed_origin = urlsplit(origin)
    if parsed_origin.netloc == request.headers.get("host") and parsed_origin.scheme == request.url.scheme:
        return False
    if (
        request.url.scheme == "http"
        and parsed_origin.scheme == "http"
        and _is_loopback_origin(origin)
        and _is_loopback_request(request)
    ):
        return False
    allowed_origins = {
        value.strip()
        for value in os.environ.get("SOLVEX_ALLOWED_ORIGINS", "*").split(",")
        if value.strip() and value.strip() != "*"
    }
    if origin not in allowed_origins:
        raise HTTPException(403, "Hospital dashboard requests must come from an allowed origin.")
    if request.url.scheme != "https":
        raise HTTPException(400, "Cross-origin hospital dashboard access requires HTTPS.")
    return True


def _is_loopback_origin(origin: str) -> bool:
    hostname = urlsplit(origin).hostname
    if not hostname:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


@router.post("/api/hospital/login")
async def hospital_login(payload: HospitalLoginIn, request: Request, response: Response):
    cross_origin = _require_hospital_origin(request)
    client_ip = request.client.host if request.client else "unknown"
    retry_after = hit_rate_limit(f"hospital-login:{client_ip}", limit=10, window_seconds=60)
    if retry_after:
        raise HTTPException(429, "Too many hospital sign-in attempts.", headers={"Retry-After": str(retry_after)})
    hospital_name = payload.hospital_name.strip()
    has_regular_code = verify_hospital_access_code(hospital_name, payload.access_code)
    demo_login = (
        not has_regular_code
        and hospital_demo_mode_enabled()
        and _is_loopback_request(request)
        and verify_hospital_demo_code(payload.access_code)
    )
    if not has_regular_code and not demo_login:
        raise HTTPException(401, "Hospital name or access code is incorrect.")
    hospital = await run_in_threadpool(
        lambda: next((row for row in list_hospitals() if row["name"] == hospital_name), None)
    )
    if not hospital or (hospital["verification_status"] != "verified" and not demo_login):
        raise HTTPException(403, "This hospital is not verified for dashboard access.")
    token = create_hospital_session(hospital_name, demo=demo_login)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="none" if cross_origin else "strict",
        path="/",
    )
    return {"ok": True, "hospital": hospital_name, "demo": demo_login}


def _is_loopback_request(request: Request) -> bool:
    client = request.client
    host = request.headers.get("host", "")
    hostname = urlsplit(f"//{host}").hostname
    if client is None or not hostname:
        return False
    try:
        client_is_loopback = ipaddress.ip_address(client.host).is_loopback
    except ValueError:
        return False
    if hostname.lower() == "localhost":
        return client_is_loopback
    try:
        return client_is_loopback and ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


@router.post("/api/hospital/logout")
async def hospital_logout(request: Request, response: Response):
    cross_origin = _require_hospital_origin(request)
    delete_hospital_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="none" if cross_origin else "strict",
    )
    return {"ok": True}


@router.get("/api/hospital/me")
async def hospital_me(request: Request):
    return {
        "hospital": _hospital_session(request),
        "demo": is_hospital_demo_session(request.cookies.get(SESSION_COOKIE)),
    }


@router.get("/api/hospital/alerts")
async def hospital_alert_inbox(request: Request):
    hospital_name = _hospital_session(request)
    return await run_in_threadpool(list_hospital_alerts, hospital_name)


@router.post("/api/hospital/alerts/{alert_id}/ack")
async def hospital_acknowledge_alert(alert_id: str, request: Request):
    hospital_name = _hospital_session(request)
    delivery = await run_in_threadpool(acknowledge_hospital_alert, alert_id, hospital_name)
    if delivery is None:
        raise HTTPException(404, "Alert not found for this hospital.")
    await hub.send_hospital(
        hospital_name,
        {"type": "hospital_alert_updated", "delivery": delivery},
    )
    return delivery


@router.websocket("/ws/hospital")
async def hospital_websocket_endpoint(ws: WebSocket):
    origin = ws.headers.get("origin")
    host = ws.headers.get("host")
    parsed_origin = urlsplit(origin) if origin else None
    same_origin = bool(
        parsed_origin
        and parsed_origin.netloc == host
        and parsed_origin.scheme == ws.url.scheme
    )
    local_cross_origin = bool(
        origin
        and ws.url.scheme == "ws"
        and parsed_origin
        and parsed_origin.scheme == "http"
        and _is_loopback_origin(origin)
        and _is_loopback_request(ws)
    )
    allowed_origins = {
        value.strip()
        for value in os.environ.get("SOLVEX_ALLOWED_ORIGINS", "*").split(",")
        if value.strip() and value.strip() != "*"
    }
    if origin and not same_origin and not local_cross_origin and (
        origin not in allowed_origins or ws.url.scheme != "wss"
    ):
        await ws.close(code=4403, reason="Hospital dashboard origin is not allowed.")
        return
    hospital_name = get_hospital_for_session(ws.cookies.get(SESSION_COOKIE))
    if not hospital_name:
        await ws.close(code=4401, reason="Hospital sign-in is required.")
        return
    try:
        await hub.connect_hospital(ws, hospital_name)
        items = await run_in_threadpool(list_hospital_alerts, hospital_name)
        await ws.send_json({"type": "hospital_snapshot", "items": items})
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=60)
            except asyncio.TimeoutError:
                if get_hospital_for_session(ws.cookies.get(SESSION_COOKIE)) is None:
                    await ws.close(code=4401, reason="Hospital session expired.")
                    break
        hub.disconnect(ws)
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        logger.exception("Unexpected hospital WebSocket failure.")
        hub.disconnect(ws)
        try:
            await ws.close(code=1011, reason="Unexpected server error")
        except Exception:
            logger.debug("Hospital WebSocket was already closed after an unexpected failure.")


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
    dependencies=[Depends(require_role("device", "gateway", "operator"))],
)
async def update_details(alert_id: str, body: DetailsUpdate, request: Request):
    _, account_user = await _account_user_for_request(request, required=False)
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    if account_user:
        owner_id = await run_in_threadpool(get_alert_user_id, alert_id)
        if owner_id != account_user["id"]:
            raise HTTPException(403, "This account cannot update the alert.")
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
