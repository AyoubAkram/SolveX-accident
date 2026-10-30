"""HTTP and WebSocket routes for the SolveX API."""

import time
import uuid

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from solvex.contracts import AlertIn, DetailsUpdate, StatusUpdate
from solvex.analysis import compute_severity
from solvex.realtime import hub
from solvex.storage import (
    get_alert,
    insert_alert,
    list_alerts,
    merge_alert_data,
    transition_status,
    database_ready,
)

router = APIRouter()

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


@router.post("/alerts", status_code=201)
async def create_alert(payload: AlertIn):
    alert_id = uuid.uuid4().hex[:8]
    alert_data = payload.model_dump(mode="json")
    analysis = {"severity": compute_severity(alert_data), "hospitals": []}
    alert = await run_in_threadpool(
        insert_alert,
        alert_id,
        time.time(),
        payload.model_dump_json(),
        analysis,
    )
    await hub.broadcast({"type": "alert_created", "alert": alert})
    return alert


@router.get("/alerts")
async def alerts():
    return await run_in_threadpool(list_alerts)


@router.get("/alerts/{alert_id}")
async def alert_detail(alert_id: str):
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.patch("/alerts/{alert_id}")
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


@router.patch("/alerts/{alert_id}/details")
async def update_details(alert_id: str, body: DetailsUpdate):
    alert = await run_in_threadpool(get_alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "No details provided")
    updated_data = {**alert["data"], **changes}
    analysis = {"severity": compute_severity(updated_data), "hospitals": []}
    alert = await run_in_threadpool(merge_alert_data, alert_id, changes, analysis)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    await hub.broadcast({"type": "alert_updated", "alert": alert})
    return alert


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await hub.connect(ws)
    try:
        snapshot = await run_in_threadpool(list_alerts)
        await ws.send_json({"type": "snapshot", "alerts": snapshot})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)
