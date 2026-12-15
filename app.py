"""Draft-only deployment bootstrap. No provider credentials or send operations."""
from fastapi import FastAPI, HTTPException

app = FastAPI(title="PWC Messaging Bridge", docs_url=None, redoc_url=None, openapi_url=None)

@app.get("/health")
def health():
    return {"status": "ok", "mode": "draft-only-bootstrap", "sending_enabled": False}

@app.get("/ready")
def ready():
    return {"status": "bootstrap_ready", "webhook_enabled": False, "mcp_enabled": False}

@app.post("/webhooks/unipile")
def webhook():
    # Fail closed until the provider signature contract and durable ingress are implemented.
    raise HTTPException(status_code=503, detail="Webhook ingestion not configured")
