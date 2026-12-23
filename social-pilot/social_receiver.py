"""Isolated social pilot receiver. No provider credentials, AI calls, or sends.

Persist metadata only; pending_context is NOT an AI-generated draft. The
webhook is disabled until an operator configures an exact scope and secret.
"""
import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from social_pilot import PROVIDERS, normalize_social
from webhooks import MAX_BODY, identifier

log = logging.getLogger("uvicorn.error")

app = FastAPI(title="Social pilot", docs_url=None, redoc_url=None, openapi_url=None)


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
            if provider not in PROVIDERS or not account.startswith("acc_") or "*" in (account, chat):
                return None
            allowed.add((provider, account, chat))
        if not secret or not path.is_absolute() or not path.parent.is_dir():
            return None
    except (TypeError, ValueError, OSError):
        return None
    return secret, path, allowed


def record_event(path, event):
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
            return state


@app.get("/health")
def health():
    return {"status": "ok", "mode": "metadata_only", "sending_enabled": False,
            "webhook_configured": config() is not None}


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
        state = await run_in_threadpool(record_event, path, event)
    except (sqlite3.Error, OSError) as exc:
        log.warning("social_pilot storage unavailable: %s code=%s", type(exc).__name__, getattr(exc, "sqlite_errorname", None) or getattr(exc, "errno", None))
        raise HTTPException(503, "Storage unavailable") from None
    if state == "conflict":
        raise HTTPException(409, "Event conflict")
    log.info("social_pilot authenticated scoped event outcome=%s", state)
    return {"status": state}
