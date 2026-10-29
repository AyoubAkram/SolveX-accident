"""HTTP and WebSocket routes for the SolveX API."""

import time
import uuid

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse

from solvex.contracts import AlertIn, DetailsUpdate, StatusUpdate
from solvex.realtime import hub
from solvex.storage import (
    get_alert,
    insert_alert,
    list_alerts,
    set_alert_data,
    set_status,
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
    return {"ok": True}


@router.post("/alerts", status_code=201)
async def create_alert(payload: AlertIn):
    alert_id = uuid.uuid4().hex[:8]
    insert_alert(alert_id, time.time(), payload.model_dump_json())
    alert = get_alert(alert_id)
    await hub.broadcast({"type": "alert_created", "alert": alert})
    return alert


@router.get("/alerts")
async def alerts():
    return list_alerts()


@router.get("/alerts/{alert_id}")
async def alert_detail(alert_id: str):
    alert = get_alert(alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.patch("/alerts/{alert_id}")
async def update_status(alert_id: str, body: StatusUpdate):
    alert = get_alert(alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    if body.status not in ALLOWED_NEXT[alert["status"]]:
        raise HTTPException(409, f"Cannot go from '{alert['status']}' to '{body.status}'")
    set_status(alert_id, body.status)
    alert = get_alert(alert_id)
    await hub.broadcast({"type": "alert_updated", "alert": alert})
    return alert


@router.patch("/alerts/{alert_id}/details")
async def update_details(alert_id: str, body: DetailsUpdate):
    alert = get_alert(alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "No details provided")
    set_alert_data(alert_id, {**alert["data"], **changes})
    alert = get_alert(alert_id)
    await hub.broadcast({"type": "alert_updated", "alert": alert})
    return alert


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await hub.connect(ws)
    try:
        await ws.send_json({"type": "snapshot", "alerts": list_alerts()})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)
