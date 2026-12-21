"""Scoped webhook ingestion only. No AI callbacks or send capability."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from database import migrate, database_ready, store_event, migrate_subscriptions, subscription_schema_ready
from webhooks import verify, normalize, MAX_BODY, unique_keys
import json
from mcp_discovery import router as mcp_router, enabled as mcp_discovery_enabled, events_enabled

from event_worker import tick
from processing_audit import migrate_audit, reconcile_one
from reply_ledger import migrate_replies
from conversation_policy import migrate_policy
from reply_eligibility import sending_enabled, OPT_OUT

def worker_configured():
    return events_enabled() and os.getenv("MCP_DELIVERY_ENABLED","").lower()=="true"

async def delivery_loop(stop):
    while not stop.is_set():
        try:
            if worker_configured():
                await run_in_threadpool(tick)
                await run_in_threadpool(reconcile_one)
        except Exception:
            logging.getLogger(__name__).error("Event delivery iteration failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass

@asynccontextmanager
async def lifespan(app):
    migrated = False
    if os.environ.get("DATABASE_URL"):
        try:
            await run_in_threadpool(migrate)
            await run_in_threadpool(migrate_subscriptions)
            migrated = True
            try:
                await run_in_threadpool(migrate_replies)
                await run_in_threadpool(migrate_policy)
                await run_in_threadpool(migrate_audit)
            except Exception:
                logging.getLogger(__name__).error("Reply migration failed; reply ledger unavailable")
        except Exception:
            logging.getLogger(__name__).error("Database migration failed")
    stop = asyncio.Event()
    task = asyncio.create_task(delivery_loop(stop)) if migrated and worker_configured() else None
    app.state.delivery_task = task
    try:
        yield
    finally:
        stop.set()
        if task is not None:
            await task

app = FastAPI(title="PWC Messaging Bridge", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(mcp_router)
from operator_console import router as operator_router
app.include_router(operator_router)

def configured():
    return os.environ.get("WEBHOOK_ENABLED", "").lower() == "true" and all(
        os.environ.get(key, "").strip() for key in
        ("UNIPILE_WEBHOOK_SECRET", "UNIPILE_ACCOUNT_ID", "UNIPILE_TEST_CHAT_ID"))

@app.get("/health")
def health():
    return {"status": "ok", "mode": "controlled-reply-pilot" if sending_enabled() else "draft-only-bootstrap", "sending_enabled": sending_enabled()}

@app.get("/ready")
def ready():
    if not database_ready():
        return JSONResponse(status_code=503, content={"status": "database_not_ready", "database_connected": False, "webhook_enabled": False, "mcp_enabled": False})
    return {"status": "database_ready", "database_connected": True, "webhook_enabled": bool(configured()), "mcp_enabled": False, "mcp_discovery_enabled": mcp_discovery_enabled(), "subscription_schema_ready": subscription_schema_ready(), "mcp_events_configured": events_enabled(), "delivery_worker_running": bool(getattr(app.state,"delivery_task",None) and not app.state.delivery_task.done())}

@app.post("/webhooks/unipile")
async def webhook(request: Request):
    if not configured():
        raise HTTPException(status_code=503, detail="Webhook ingestion disabled or incomplete")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Expected JSON")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(status_code=413, detail="Payload too large")
        body.extend(chunk)
    raw = bytes(body)
    if not verify(raw, request.headers.get("unipile-signature"), os.environ["UNIPILE_WEBHOOK_SECRET"]):
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        event = normalize(raw, os.environ["UNIPILE_ACCOUNT_ID"], None if os.getenv("MCP_ACCOUNT_WIDE_ENABLED","").lower()=="true" else os.environ["UNIPILE_TEST_CHAT_ID"])
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise HTTPException(status_code=400, detail="Invalid event") from None
    if event is None:
        return {"received": True, "result": "ignored"}
    try:
        # Only inspect authenticated, normalized inbound personal-chat events.
        # Persist the suppression flag atomically with the event; never store text.
        opt_out = False
        if event[6] == "inbound" and event[4].startswith("CLASSIC_2-"):
            payload = json.loads(raw, object_pairs_hook=unique_keys)["payload"]
            text = payload.get("text")
            opt_out = isinstance(text, str) and bool(OPT_OUT.search(text))
        result = await run_in_threadpool(store_event, event, opt_out=opt_out)
    except Exception:
        logging.getLogger(__name__).error("Webhook metadata persistence failed")
        raise HTTPException(status_code=503, detail="Storage unavailable") from None
    return {"received": True, "result": result}
