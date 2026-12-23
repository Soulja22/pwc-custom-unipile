"""Independent, read-only MCP discovery and authenticated OAuth resource.

No Unipile credentials or send tool. Incoming message content is never stored
or exposed here. All data lookups are restricted to the exact pilot scope.
"""
import json
import os
from contextlib import closing
from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from jwt import PyJWKClient
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

import social_events

SCOPE = "pwc.social.read"
VERSION = "2026-07-28"
MAX_RPC = 65536
KEYS = ("SOCIAL_MCP_ISSUER", "SOCIAL_MCP_JWKS_URL", "SOCIAL_MCP_RESOURCE", "SOCIAL_MCP_ALLOWED_SUBJECT")


def oauth_config():
    if os.getenv("SOCIAL_MCP_ENABLED") != "true":
        raise ValueError("MCP disabled")
    values = {k: os.getenv(k, "").strip() for k in KEYS}
    if not all(values.values()):
        raise ValueError("OAuth configuration incomplete")
    for key in KEYS[:3]:
        url = urlsplit(values[key])
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Invalid OAuth URL")
    if urlsplit(values["SOCIAL_MCP_RESOURCE"]).path != "/mcp":
        raise ValueError("Invalid MCP resource path")
    return values


@lru_cache(maxsize=4)
def jwks(url):
    return PyJWKClient(url, cache_jwk_set=True, lifespan=300, timeout=5)


def authenticate(token):
    cfg = oauth_config()
    if not isinstance(token, str) or not 0 < len(token) <= 16384:
        raise ValueError("Invalid token")
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise ValueError("Invalid signing algorithm")
    key = jwks(cfg["SOCIAL_MCP_JWKS_URL"]).get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"],
                        issuer=cfg["SOCIAL_MCP_ISSUER"], audience=cfg["SOCIAL_MCP_RESOURCE"],
                        options={"require": ["exp", "iat", "sub", "iss", "aud"]}, leeway=15)
    if claims["sub"] != cfg["SOCIAL_MCP_ALLOWED_SUBJECT"]:
        raise ValueError("Unauthorised subject")
    scopes = claims.get("scope")
    if not isinstance(scopes, str) or SCOPE not in scopes.split():
        raise ValueError("Read scope required")
    return claims["sub"]


def rpc_error(rid, code, msg, data=None):
    err = {"code": code, "message": msg}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def result(rid, value):
    return {"jsonrpc": "2.0", "id": rid, "result": value}


def tool_result(value):
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


def tools():
    scheme = [{"type": "oauth2", "scopes": [SCOPE]}]
    common = {"securitySchemes": scheme, "_meta": {"securitySchemes": scheme},
              "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
    return [
        {**common, "name": "pwc_social_health", "description": "Report isolated social pilot status. No sending capability or conversation content.",
         "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {**common, "name": "pwc_social_verify_event", "description": "Check an exact inbound event within the authorised pilot conversation. Metadata only. Does not permit sending.",
         "inputSchema": {"type": "object", "properties": {
             "provider": {"type": "string", "enum": ["instagram", "facebook"]},
             "conversation_id": {"type": "string"}, "message_id": {"type": "string"}},
             "required": ["provider", "conversation_id", "message_id"], "additionalProperties": False}}
    ]


def dispatch(req, principal, settings):
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        return rpc_error(None, -32600, "Invalid request")
    rid, method = req.get("id"), req["method"]
    params = req.get("params", {})
    if method == "server/discover":
        caps = {"tools": {}}
        if social_events.configured(settings):
            caps["events"] = {}
        return result(rid, {"resultType": "complete", "supportedVersions": [VERSION], "capabilities": caps})
    if method == "ping":
        return result(rid, {})
    if method == "tools/list":
        return result(rid, {"tools": tools()})
    if method == "events/list" and social_events.configured(settings):
        return result(rid, {"events": [social_events.definition()]})
    if method in ("events/subscribe", "events/unsubscribe") and social_events.configured(settings):
        try:
            data = social_events.change_subscription(params, principal, settings, method.endswith("unsubscribe"))
            return result(rid, data)
        except social_events.CallbackNotApproved:
            return rpc_error(rid, -32015, "CallbackEndpointError", {"reason": "callback_host_not_approved"})
        except (ValueError, TypeError):
            return rpc_error(rid, -32602, "Invalid subscription or scope")
        except Exception:
            return rpc_error(rid, -32015, "CallbackEndpointError", {"reason": "subscription_failed"})
    if method == "tools/call" and isinstance(params, dict):
        name = params.get("name")
        args = params.get("arguments", {})
        try:
            if name == "pwc_social_health" and args == {}:
                return result(rid, tool_result({"status": "ok", "mode": "metadata_only",
                    "sending_enabled": False, "events_configured": social_events.configured(settings),
                    "delivery_enabled": social_events.delivery_enabled(settings),
                    **social_events.health(settings)}))
            if name == "pwc_social_verify_event" and isinstance(args, dict) and set(args) == {"provider", "conversation_id", "message_id"}:
                return result(rid, tool_result(social_events.verify_event(settings, args)))
        except Exception:
            return result(rid, {"isError": True, "content": [{"type": "text", "text": "Event unavailable or outside pilot scope."}]})
        return rpc_error(rid, -32602, "Unknown tool or invalid arguments")
    return rpc_error(rid, -32601, "Method not available")


def make_router(settings_fn):
    router = APIRouter()

    @router.get("/.well-known/oauth-protected-resource")
    @router.get("/.well-known/oauth-protected-resource/mcp")
    def metadata():
        try:
            cfg = oauth_config()
        except ValueError:
            raise HTTPException(404, "OAuth not configured") from None
        return {"resource": cfg["SOCIAL_MCP_RESOURCE"], "authorization_servers": [cfg["SOCIAL_MCP_ISSUER"]],
                "scopes_supported": [SCOPE], "bearer_methods_supported": ["header"]}

    @router.post("/mcp")
    async def rpc(request: Request):
        try:
            cfg = oauth_config()
        except ValueError:
            raise HTTPException(503, "MCP disabled") from None
        token = request.headers.get("authorization", "")
        url = urlsplit(cfg["SOCIAL_MCP_RESOURCE"])
        challenge = 'Bearer resource_metadata="' + url.scheme + "://" + url.netloc + '/.well-known/oauth-protected-resource", scope="' + SCOPE + '"'
        try:
            if not token.startswith("Bearer "):
                raise ValueError("Token missing")
            principal = await run_in_threadpool(authenticate, token[7:])
        except Exception:
            raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": challenge}) from None
        origin = request.headers.get("origin")
        if origin and origin != os.getenv("SOCIAL_MCP_ALLOWED_ORIGIN"):
            raise HTTPException(403, "Origin not allowed")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_RPC:
                raise HTTPException(413, "Request too large")
            body.extend(chunk)
        try:
            req = json.loads(body)
        except (ValueError, RecursionError):
            return rpc_error(None, -32700, "Parse error")
        return await run_in_threadpool(dispatch, req, principal, settings_fn())

    return router
