"""MCP 2.0 discovery foundation; subscription delivery intentionally disabled."""
import os
import hmac
from fastapi import APIRouter, Request, HTTPException

from starlette.concurrency import run_in_threadpool
from mcp_events import definition
from subscriptions import cipher, cancel_subscription
from event_worker import verify_and_register

def events_enabled():
    if not enabled() or os.getenv("MCP_EVENTS_ENABLED","").lower()!="true":
        return False
    if not all(os.getenv(k) for k in ("MCP_CALLBACK_HOST","UNIPILE_ACCOUNT_ID","UNIPILE_TEST_CHAT_ID")):
        return False
    try:
        cipher()
        return True
    except (ValueError, RuntimeError):
        return False

router = APIRouter()
VERSION = "2026-07-28"
MAX_RPC = 65536

def enabled():
    return os.getenv("MCP_ENABLED", "").lower() == "true" and len(os.getenv("MCP_ACCESS_TOKEN", "")) >= 32

def dispatch(req):
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        return {"jsonrpc":"2.0","id":None,"error":{"code":-32600,"message":"Invalid Request"}}
    rid = req.get("id")
    method = req["method"]
    if method == "server/discover":
        result = {"resultType":"complete","supportedVersions":[VERSION],"capabilities":{"tools":{}}}
        if events_enabled():
            result["capabilities"]["events"] = {}
    elif method == "events/list" and events_enabled():
        result = {"events":[definition()]}
    elif method in ("events/subscribe","events/unsubscribe") and events_enabled():
        from mcp_events import validate_request
        params=req.get("params")
        account=os.environ["UNIPILE_ACCOUNT_ID"]
        chat=os.environ["UNIPILE_TEST_CHAT_ID"]
        host=os.environ["MCP_CALLBACK_HOST"]
        try:
            validate_request(params,chat,host,unsubscribe=method=="events/unsubscribe")
        except (ValueError,TypeError):
            return {"jsonrpc":"2.0","id":rid,"error":{"code":-32602,"message":"Invalid event parameters"}}
        try:
            if method=="events/subscribe":
                result=verify_and_register(params,"pwc-staging",account,chat,host)
            else:
                cancel_subscription(params,"pwc-staging",account,chat,host)
                result={}
        except Exception:
            return {"jsonrpc":"2.0","id":rid,"error":{"code":-32015,"message":"CallbackEndpointError","data":{"reason":"challenge_failed"}}}
    elif method == "tools/list":
        result = {"tools":[{"name":"pwc_get_system_health","description":"Report draft-only bridge capability status; no message content.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":False}}]}
    elif method == "tools/call" and req.get("params") == {"name":"pwc_get_system_health","arguments":{}}:
        result = {"content":[{"type":"text","text":"Draft-only MCP discovery. Event subscriptions and messaging disabled."}]}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc":"2.0","id":rid,"error":{"code":-32601,"message":"Method not available"}}
    return {"jsonrpc":"2.0","id":rid,"result":result}

@router.post("/mcp")
async def rpc(request: Request):
    if not enabled():
        raise HTTPException(503,"MCP discovery disabled")
    supplied = request.headers.get("authorization","").encode()
    expected = ("Bearer "+os.environ["MCP_ACCESS_TOKEN"]).encode()
    if not hmac.compare_digest(supplied,expected):
        raise HTTPException(401,"Unauthorized",headers={"WWW-Authenticate":"Bearer"})
    origin = request.headers.get("origin")
    if origin and origin != os.getenv("MCP_ALLOWED_ORIGIN"):
        raise HTTPException(403,"Origin not allowed")
    import json
    data = bytearray()
    async for chunk in request.stream():
        if len(data)+len(chunk)>MAX_RPC:
            raise HTTPException(413,"Request too large")
        data.extend(chunk)
    try:
        req = json.loads(data)
    except (ValueError, RecursionError):
        return {"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
    return await run_in_threadpool(dispatch, req)
