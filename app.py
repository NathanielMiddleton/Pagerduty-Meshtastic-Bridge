"""HTTP side of the bridge: receives PagerDuty Generic Webhooks (V3)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections import OrderedDict
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .config import settings
from .formatter import format_event
from .mesh import MeshSender, OutboundMessage
from .pd_client import PagerDutyClient

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bridge")

pd = PagerDutyClient(settings.pd_api_token, settings.pd_from_email)
_seen: "OrderedDict[str, None]" = OrderedDict()  # recent webhook event IDs (PagerDuty retries deliveries)


def _remember(event_id: str) -> bool:
    """Return False if we've already processed this event ID."""
    if event_id in _seen:
        return False
    _seen[event_id] = None
    while len(_seen) > 2000:
        _seen.popitem(last=False)
    return True


def _handle_mesh_command(action: str, number: int, sender: str) -> str | None:
    incident_id = mesh.incidents.get(number) or pd.find_by_number(number)
    if not incident_id:
        return f"PD: unknown incident #{number}"
    if pd.set_status(incident_id, action):
        verb = "acknowledged" if action == "acknowledged" else "resolved"
        return f"PD: #{number} {verb} via mesh ({sender})"
    return f"PD: failed to update #{number}"


mesh = MeshSender(on_command=_handle_mesh_command)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not settings.pd_webhook_secret:
        log.warning("PD_WEBHOOK_SECRET is empty: signature verification DISABLED (dev only!)")
    mesh.start()
    yield
    mesh.stop()


app = FastAPI(title="PagerDuty -> Meshtastic bridge", lifespan=lifespan)


def verify_signature(raw_body: bytes, header: str | None) -> None:
    """PagerDuty V3: X-PagerDuty-Signature contains one or more 'v1=<hex hmac-sha256>' values."""
    if not settings.pd_webhook_secret:
        return
    if not header:
        raise HTTPException(status_code=401, detail="missing signature")
    expected = hmac.new(settings.pd_webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    for sig in header.split(","):
        sig = sig.strip()
        if sig.startswith("v1=") and hmac.compare_digest(sig[3:], expected):
            return
    raise HTTPException(status_code=401, detail="bad signature")


@app.post("/webhooks/pagerduty")
async def pagerduty_webhook(request: Request, x_pagerduty_signature: str | None = Header(default=None)):
    raw = await request.body()
    verify_signature(raw, x_pagerduty_signature)

    try:
        event = json.loads(raw).get("event") or {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="invalid json")

    etype = event.get("event_type", "")
    event_id = event.get("id", "")

    if etype == "pagey.ping":  # sent by PagerDuty's "Send Test Event" button
        return {"ok": True, "ping": True}

    if event_id and not _remember(event_id):
        return {"ok": True, "duplicate": True}

    if etype not in settings.event_types:
        return {"ok": True, "ignored": etype}

    text = format_event(event, max_bytes=settings.mesh_max_bytes, include_ack_hint=pd.enabled)
    if not text:
        return {"ok": True, "ignored": "unsupported payload"}

    data = event.get("data") or {}
    queued = mesh.enqueue(OutboundMessage(text=text, incident_number=data.get("number"), incident_id=data.get("id")))
    if not queued:
        # Non-2xx makes PagerDuty retry later with backoff.
        return JSONResponse(status_code=503, content={"ok": False, "error": "queue full"})

    log.info("Queued %s #%s (%d bytes)", etype, data.get("number"), len(text.encode()))
    return {"ok": True, "queued": True}


@app.get("/healthz")
async def healthz():
    status = {"mesh_connected": mesh.connected(), "queue_depth": mesh.queue_depth(), "pd_write_enabled": pd.enabled}
    return JSONResponse(status_code=200 if status["mesh_connected"] else 503, content=status)
