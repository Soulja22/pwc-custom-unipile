"""Isolated social pilot receiver. No provider credentials, AI calls, or sends.

Persist metadata only; pending_context is NOT an AI-generated draft. The
webhook is disabled until an operator configures an exact scope and secret.
"""
import asyncio
import json
import logging
import os
import sqlite3
from contextlib import closing, asynccontextmanager, suppress
from datetime import timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from social_pilot import PROVIDERS, normalize_social
from webhooks import MAX_BODY, identifier

log = logging.getLogger("uvicorn.error")

import social_events
import social_production
from social_mcp import make_router, oauth_config


async def callback_worker(wake):
    while True:
        try:
            settings = config()
            if settings and social_production.marker(settings[2]) in settings[2]:
                await asyncio.to_thread(social_production.tick, settings)
            if social_events.delivery_enabled(settings):
                await asyncio.to_thread(social_events.tick, settings)
        except Exception:
            log.warning("social_pilot native event worker unavailable")
        try:
            await asyncio.wait_for(wake.wait(), timeout=2 if social_events.delivery_enabled(config()) else 60)
        except asyncio.TimeoutError:
            pass
        wake.clear()


@asynccontextmanager
async def lifespan(application):
    application.state.wake = asyncio.Event()
    task = asyncio.create_task(callback_worker(application.state.wake))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Social pilot", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def config():
    if os.getenv("SOCIAL_PILOT_ENABLED", "") != "true":
        return None
    secret = os.getenv("SOCIAL_PILOT_WEBHOOK_SECRET", "")
    path = Path(os.getenv("SOCIAL_PILOT_DB_PATH", "/data/social.sqlite3"))
    try:
        items = json.loads(os.getenv("SOCIAL_PILOT_SCOPE_JSON", "[]"))
        if not isinstance(items, list) or not 1 <= len(items) <= 2:
            return None
        allowed = set()
        for item in items:
            if not isinstance(item, list) or len(item) != 3:
                return None
            provider, account, chat = map(identifier, item)
            if provider not in PROVIDERS or not account.startswith("acc_") or "*" in (account, chat) or chat==social_production.MARKER:
                return None
            allowed.add((provider, account, chat))
        marker=social_production.marker(allowed)
        if marker:
            allowed.add(marker)
        if not secret or not path.is_absolute() or not path.parent.is_dir():
            return None
    except (TypeError, ValueError, OSError):
        return None
    return secret, path, allowed


def record_event(path, event, settings=None):
    key = (event.provider, event.account, event.conversation)
    stamp = event.occurred_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    with closing(sqlite3.connect(path, timeout=10)) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS events (
            provider TEXT, account TEXT, chat TEXT, event_id TEXT,
            message_id TEXT, stamp TEXT, direction TEXT, state TEXT,
            PRIMARY KEY(provider, account, event_id),
            UNIQUE(provider, account, chat, message_id))""")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if settings and not social_production.accepted_record(conn,event,settings):
                return "ignored"
            old = conn.execute("""SELECT chat,message_id,stamp,direction FROM events
                WHERE provider=? AND account=? AND event_id=?""",
                (event.provider, event.account, event.event_id)).fetchone()
            if old is not None:
                return "duplicate" if old == (event.conversation, event.message_id, stamp, event.direction) else "conflict"
            old = conn.execute("""SELECT stamp,direction FROM events
                WHERE provider=? AND account=? AND chat=? AND message_id=?""",
                key + (event.message_id,)).fetchone()
            if old is not None:
                return "duplicate" if old == (stamp, event.direction) else "conflict"
            if event.direction == "outbound":
                state = "manual_observed"
            elif conn.execute("""SELECT 1 FROM events WHERE provider=? AND account=? AND chat=?
                AND direction='outbound' AND stamp>=? LIMIT 1""", key + (stamp,)).fetchone():
                state = "suppressed"
            else:
                state = "pending_context"
            conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                         key + (event.event_id, event.message_id, stamp, event.direction, state))
            if event.direction == "outbound":
                conn.execute("""UPDATE events SET state='suppressed' WHERE provider=? AND account=?
                    AND chat=? AND stamp<=? AND state='pending_context'""", key + (stamp,))
            if state == "pending_context":
                social_events.enqueue(conn, event, stamp, settings)
            return state


@app.get("/health")
def health():
    try:
        oauth_config()
        mcp_configured = True
    except ValueError:
        mcp_configured = False
    return {"status": "ok", "mode": "metadata_only", "sending_enabled": False,
            "webhook_configured": config() is not None, "mcp_configured": mcp_configured,
            "native_delivery_enabled": mcp_configured and social_events.delivery_enabled(config())}


@app.post("/webhooks/social")
async def receive(request: Request):
    settings = config()
    if settings is None:
        raise HTTPException(503, "Pilot not configured")
    secret, path, allowed = settings
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Body too large")
        body.extend(chunk)
    try:
        event = normalize_social(bytes(body), request.headers.get("unipile-signature"), secret, allowed)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(400, "Invalid event") from None
    if event is None:
        return {"status": "ignored"}
    try:
        state = await run_in_threadpool(record_event, path, event, settings)
    except (sqlite3.Error, OSError) as exc:
        log.warning("social_pilot storage unavailable: %s code=%s", type(exc).__name__, getattr(exc, "sqlite_errorname", None) or getattr(exc, "errno", None))
        raise HTTPException(503, "Storage unavailable") from None
    if state == "conflict":
        raise HTTPException(409, "Event conflict")
    if hasattr(request.app.state, "wake"):
        request.app.state.wake.set()
    log.info("social_pilot authenticated scoped event outcome=%s", state)
    return {"status": state}


app.include_router(make_router(config))
