"""Draft-only deployment foundation. No provider credentials or send operations."""
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from database import migrate, database_ready

@asynccontextmanager
async def lifespan(app):
    if os.environ.get("DATABASE_URL"):
        try:
            await run_in_threadpool(migrate)
        except Exception:
            logging.getLogger(__name__).error("Database migration failed; check database connectivity and permissions")
    yield

app = FastAPI(title="PWC Messaging Bridge", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

@app.get("/health")
def health():
    return {"status": "ok", "mode": "draft-only-bootstrap", "sending_enabled": False}

@app.get("/ready")
def ready():
    if not database_ready():
        return JSONResponse(status_code=503, content={"status": "database_not_ready", "database_connected": False, "webhook_enabled": False, "mcp_enabled": False})
    return {"status": "database_ready", "database_connected": True, "webhook_enabled": False, "mcp_enabled": False}

@app.post("/webhooks/unipile")
def webhook():
    raise HTTPException(status_code=503, detail="Webhook ingestion not configured")
