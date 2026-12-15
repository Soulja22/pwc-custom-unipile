"""MCP 2.0 discovery foundation; subscription delivery intentionally disabled."""
import os
import hmac
from fastapi import APIRouter, Request, HTTPException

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
    return dispatch(req)
