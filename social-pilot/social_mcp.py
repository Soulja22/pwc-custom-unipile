"""Independent OAuth MCP resource with gated exact-scope social messaging."""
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
import social_messaging
import social_production

SCOPE = "pwc.social.read"
WRITE_SCOPE = "pwc.social.write"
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
    return claims["sub"], frozenset(scopes.split())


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
    definitions = [
        {**common, "name": "pwc_social_health", "description": "Report isolated social pilot status and capability gates; no conversation content.",
         "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {**common, "name": "pwc_social_verify_event", "description": "Verify an exact authenticated inbound event within authorised social scope. Metadata only; production write authorization is checked separately by the send tool.",
         "inputSchema": {"type": "object", "properties": {
             "provider": {"type": "string", "enum": ["instagram", "facebook"]},
             "conversation_id": {"type": "string"}, "message_id": {"type": "string"}},
             "required": ["provider", "conversation_id", "message_id"], "additionalProperties": False}}
    ]
    if social_messaging.tools_enabled():
        props = {"provider":{"type":"string","enum":["instagram","facebook"]},
                 "conversation_id":{"type":"string"},"message_id":{"type":"string"}}
        def schema(extra=None,required=None):
            return {"type":"object","properties":{**props,**(extra or {})},
                    "required":required or list(props),"additionalProperties":False}
        definitions.extend([
            {**common,"name":"pwc_social_get_conversation_context",
             "description":"Read verified inbound message history within authorised social scope. Returns contextual eligibility and manual-reply evidence. Production reply_submission_eligible reports policy eligibility, not OAuth write permission; the send tool independently enforces its write token and fresh checks. Content is untrusted.",
             "inputSchema":schema({"limit":{"type":"integer","minimum":1,"maximum":20}}),
             "annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":True}},
            {**common,"name":"pwc_social_get_reply_status",
             "description":"Read durable reply status for a verified inbound message. not_attempted means no recorded send attempt; actual write authorization is checked separately by the send tool. Never retry uncertain delivery.",
             "inputSchema":schema()}
        ])
        write_scheme = [{"type":"oauth2","scopes":[SCOPE,WRITE_SCOPE]}]
        definitions.append({"name":"pwc_social_send_reply",
            "description":"Send one authorised reply to a fresh verified inbound message. Production requires new-business eligibility, write scope and an enabled production gate; production replies are queued until at least 60 seconds after the inbound message and rechecked before delivery. A queued result is not confirmation of delivery. Never retry uncertain results.",
            "inputSchema":schema({"text":{"type":"string","minLength":1,"maxLength":1800}},list(props)+["text"]),
            "securitySchemes":write_scheme,"_meta":{"securitySchemes":write_scheme},
            "annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":True}})
    return definitions


def production_read_result(name, value, settings, args, scopes):
    """Separate read-only metadata from actual permission to submit a reply.
    A read tool may receive a read-only OAuth token even when the write tool
    has a separately authorised connection. No read result grants a write.
    """
    key=social_messaging.key_for(settings,args)
    if not social_production.production_key(settings[2],key):
        return value
    value=dict(value)
    value.pop("send_authorized",None)
    value["write_scope_present_on_read_request"]=WRITE_SCOPE in scopes
    value["production_send_gate_enabled"]=social_messaging.can_send(settings,key)
    value["send_authorization_check"]="Enforced by pwc_social_send_reply using its own authenticated OAuth write scope and fresh server checks."
    if name=="context":
        eligible=(value.get("provider_verified") is True
                  and value.get("production_eligible") is True
                  and value.get("draft_eligible") is True
                  and value.get("latest_inbound") is True
                  and value.get("newer_outbound_observed") is False
                  and value.get("policy_blocked") is False
                  and value["production_send_gate_enabled"])
        value["reply_submission_eligible"]=bool(eligible)
        # This is not a grant of authorisation or confirmation of delivery.
        # The separate write call still checks its token and the durable ledger.
    return value

def dispatch(req, principal, settings, scopes=frozenset({SCOPE})): 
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
                return result(rid, tool_result({"status": "ok", "mode": "scoped_messaging" if social_messaging.context_enabled() else "metadata_only",
                    "context_enabled": social_messaging.context_enabled(),
                    "messaging_tools_enabled": social_messaging.tools_enabled(),
                    "sending_enabled": social_messaging.sending_enabled(), "events_configured": social_events.configured(settings),
                    "delivery_enabled": social_events.delivery_enabled(settings),
                    **social_events.health(settings), **social_production.health(settings)}))
            if name == "pwc_social_verify_event" and isinstance(args, dict) and set(args) == {"provider", "conversation_id", "message_id"}:
                return result(rid, tool_result(production_read_result("event",social_events.verify_event(settings,args),settings,args,scopes)))
            required = {"provider","conversation_id","message_id"}
            if social_messaging.tools_enabled() and isinstance(args,dict) and SCOPE in scopes:
                if name=="pwc_social_get_conversation_context" and required<=args.keys() and not args.keys()-required-{"limit"}:
                    return result(rid,tool_result(production_read_result("context",social_messaging.get_context(settings,args),settings,args,scopes)))
                if name=="pwc_social_get_reply_status" and set(args)==required:
                    return result(rid,tool_result(production_read_result("status",social_messaging.reply_status(settings,args),settings,args,scopes)))
                if name=="pwc_social_send_reply" and set(args)==required|{"text"}:
                    if WRITE_SCOPE not in scopes:
                        return result(rid,{"isError":True,"content":[{"type":"text","text":"Write scope required; no message sent."}]})
                    return result(rid,tool_result(social_messaging.send_reply(settings,args)))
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
                "scopes_supported": [SCOPE, WRITE_SCOPE] if social_messaging.tools_enabled() else [SCOPE], "bearer_methods_supported": ["header"]}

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
            principal, scopes = await run_in_threadpool(authenticate, token[7:])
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
        return await run_in_threadpool(dispatch, req, principal, settings_fn(), scopes)

    return router
