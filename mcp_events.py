"""Subscription protocol helpers; no network or secret persistence in this module."""
import base64
import binascii
import hashlib
import hmac
import os
import json
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

EVENT = "messaging.inbound.received"
ACCOUNT_SCOPE = "*"

def account_events_enabled():
    return os.getenv("MCP_ACCOUNT_EVENTS_ENABLED", "").lower() == "true" and os.getenv("MCP_ACCOUNT_WIDE_ENABLED", "").lower() == "true"

def requested_scope(params, test_chat):
    args = params.get("arguments") if isinstance(params, dict) else None
    if test_chat and args == {"conversation_id": test_chat}:
        return test_chat
    if account_events_enabled() and args == {"conversation_id": ACCOUNT_SCOPE}:
        return ACCOUNT_SCOPE
    raise ValueError("Invalid event scope")

def definition():
    fields = {"conversation_id":{"type":"string"}, "message_id":{"type":"string"}}
    return {"name":EVENT,"description":("New inbound personal LinkedIn message metadata in the authorised account; use conversation_id=* for account-wide events." if account_events_enabled() else "New inbound message metadata in the authorised test conversation."),
            "delivery":["webhook"],
            "inputSchema":{"type":"object","properties":{"conversation_id":dict(fields["conversation_id"], description="Use the exact test conversation ID" + (" or * for account-wide personal events" if account_events_enabled() else ""))},
                           "required":["conversation_id"],"additionalProperties":False},
            "payloadSchema":{"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}}

def signing_key(secret):
    if not isinstance(secret,str) or not secret.startswith("whsec_"):
        raise ValueError("Invalid secret")
    try:
        key=base64.b64decode(secret[6:],validate=True)
    except (ValueError,binascii.Error):
        raise ValueError("Invalid secret") from None
    if not 24 <= len(key) <= 64:
        raise ValueError("Invalid secret length")
    return key

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False)

def subscription_id(principal,url,args):
    return "sub_"+hashlib.sha256(canonical([principal,url,EVENT,args]).encode()).hexdigest()

def signed_body(subscription,event_id,payload,secret,now=None):
    body=canonical(payload).encode()
    if len(body)>262144:
        raise ValueError("Payload too large")
    ts=str(int(time.time() if now is None else now))
    mac=hmac.new(signing_key(secret),event_id.encode()+b"."+ts.encode()+b"."+body,hashlib.sha256).digest()
    return body,{"Content-Type":"application/json","webhook-id":event_id,"webhook-timestamp":ts,
                 "webhook-signature":"v1,"+base64.b64encode(mac).decode(),"X-MCP-Subscription-Id":subscription}

def verification_payload():
    return {"type":"verification","challenge":secrets.token_urlsafe(32)}

def event_payload(event_id,conversation_id,message_id,occurred_at):
    if occurred_at.tzinfo is None:
        raise ValueError("Timezone required")
    return {"eventId":event_id,"name":EVENT,"timestamp":occurred_at.astimezone(timezone.utc).isoformat(),
            "data":{"conversation_id":conversation_id,"message_id":message_id},"cursor":None}

def validate_request(params,allowed_chat,allowed_host,unsubscribe=False):
    if not isinstance(params,dict) or params.get("name")!=EVENT or params.get("arguments")!={"conversation_id":allowed_chat} or not allowed_chat:
        raise ValueError("Invalid event or scope")
    d=params.get("delivery")
    if not isinstance(d,dict) or d.get("mode")!="webhook":
        raise ValueError("Invalid delivery")
    url=d.get("url")
    if not isinstance(url,str) or len(url)>2048:
        raise ValueError("Invalid callback")
    parsed=urlsplit(url)
    if parsed.scheme!="https" or not allowed_host or parsed.hostname!=allowed_host or parsed.username or parsed.password or parsed.fragment or parsed.port not in (None,443):
        raise ValueError("Callback not allowed")
    if not unsubscribe:
        signing_key(d.get("secret"))
        if params.get("cursor") is not None:
            raise ValueError("Replay not supported")
        ttl=params.get("ttlMs")
        if ttl is not None and (type(ttl) is not int or ttl<=0):
            raise ValueError("Invalid TTL")
    return d
