"""HTTP and WebSocket routes for the SolveX API."""

import logging
import time
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from solvex.contracts import AlertIn, DetailsUpdate, HospitalSmsRequest, StatusUpdate
from solvex.analysis import compute_severity, recommend_hospitals
from solvex.realtime import hub
from solvex.routing import RouteUnavailable, nearest_hospital_route
from solvex.security import require_role
from solvex.sms_gateway import claim_sms_attempt, mark_sms_delivered, send_twilio_sms
from solvex.storage import (
    create_alert as persist_alert,
    get_hospital_for_sms,
    get_alert,
    list_hospitals,
    list_alerts,
    merge_alert_data,
    transition_status,
    database_ready,
    hit_rate_limit,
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


@router.post(
    "/alerts",
    status_code=201,
    dependencies=[Depends(require_role("device", "gateway"))],
)
async def create_alert(
    payload: AlertIn,
    response: Response,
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

    hospital = await run_in_threadpool(get_hospital_for_sms, payload.hospital_name)
    if not hospital or hospital["verification_status"] != "verified":
        raise HTTPException(403, "SMS destinations must be verified hospitals.")
    if hospital["availability_status"] not in {"available", "limited"}:
        raise HTTPException(409, "Hospital availability is not confirmed.")
    if not hospital["phone"] or hospital["phone"] != payload.phone:
        raise HTTPException(422, "The phone number does not match the hospital record.")

    cooldown_result = claim_sms_attempt(payload.alert_id, payload.phone)
    if cooldown_result == "delivered":
        raise HTTPException(409, "An SMS was already accepted for this alert.")
    if cooldown_result == "cooldown":
        raise HTTPException(429, "An SMS attempt for this hospital is within the 60-second cooldown.")

    latitude = alert["data"]["lat"]
    longitude = alert["data"]["lng"]
    message = (
        f"SolveX accident alert {payload.alert_id}. "
        f"Location: https://maps.google.com/?q={latitude},{longitude}. "
        f"Approx. {payload.road_km:.1f} km from {hospital['name']}."
    )
    await run_in_threadpool(send_twilio_sms, payload.phone, message)
    mark_sms_delivered(payload.alert_id)
    return {"ok": True, "hospital": hospital["name"], "alert_id": payload.alert_id}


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
async def update_details(alert_id: str, body: DetailsUpdate):
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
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
