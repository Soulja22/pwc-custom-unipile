"""Human-only policy console; no messaging or opt-out reset capability."""
import os
import time
import secrets
import hashlib
import base64
import json
import hmac
from html import escape
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request as URLRequest, build_opener
from cryptography.fernet import Fernet
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from conversation_context import NoRedirect
from conversation_policy import block_reason, set_paused
from event_worker import personal_chat
import oauth_resource as auth

router=APIRouter(prefix="/operator")
COOKIE="__Host-pwc_operator"
FLOW="__Host-pwc_operator_flow"

def config():
    c=auth.config()
    client=os.environ.get("MCP_POLICY_OPERATOR_CLIENT_ID","").strip()
    secret=os.environ.get("MCP_POLICY_OPERATOR_CLIENT_SECRET","")
    key=os.environ.get("MCP_POLICY_OPERATOR_SESSION_KEY","")
    if not client or not secret or not key or os.getenv("MCP_OPERATOR_CONSOLE_ENABLED","").lower()!="true":
        raise ValueError("Console not configured")
    origin=urlsplit(c["MCP_OAUTH_RESOURCE"])
    base=origin.scheme+"://"+origin.netloc
    return c,client,secret,Fernet(key.encode()),base+"/operator/callback"

def settings():
    try:
        return config()
    except Exception:
        raise HTTPException(503,"Operator console unavailable") from None

def seal(data,cipher):
    return cipher.encrypt(json.dumps(data).encode()).decode()

def unseal(value,cipher,ttl):
    if not value or len(value)>12000:
        raise ValueError("Invalid session")
    return json.loads(cipher.decrypt(value.encode(),ttl=ttl))

def cookie(response,name,value,age):
    response.set_cookie(name,value,max_age=age,secure=True,httponly=True,samesite="lax",path="/")

def headers(response):
    response.headers["Cache-Control"]="no-store"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Content-Security-Policy"]="default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response

def page(body):
    return headers(HTMLResponse("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PWC Conversation Control</title><style>body{font:16px system-ui;margin:0;background:#fff;color:#0D087B}header{background:#0D087B;color:#FFC20A;padding:24px}main{max-width:760px;margin:32px auto;padding:24px}input{box-sizing:border-box;width:100%;padding:12px;margin:12px 0;border:1px solid #0D087B}button,a{color:#0D087B}button{padding:12px;background:#FFC20A;border:0;margin:8px 8px 8px 0;font-weight:bold}form{margin:16px 0}</style><header>PROPERTY WEALTH CORPORATION<h1>LinkedIn Conversation Control</h1></header><main>"""+body+"</main></html>"))

def operator_session(request,cipher):
    try:
        session=unseal(request.cookies.get(COOKIE),cipher,600)
        _,scopes=auth.verify_claims(session["token"])
        if auth.POLICY_SCOPE not in scopes or auth.WRITE_SCOPE in scopes:
            raise ValueError("Operator permission required")
        return session
    except Exception:
        return None

@router.get("")
def home(request:Request):
    _,_,_,cipher,_=settings()
    session=operator_session(request,cipher)
    if not session:
        return page('<p>Authorised human operators only.</p><a href="/operator/login">Sign in securely</a>')
    csrf=escape(session["csrf"],quote=True)
    return page('<form method="post" action="/operator/policy"><label>Conversation ID<input name="conversation_id" required maxlength="1024"></label><input type="hidden" name="csrf" value="'+csrf+'"><button name="action" value="lookup">Check policy</button><button name="action" value="pause">Pause replies</button><button name="action" value="resume">Resume replies</button></form><form method="post" action="/operator/logout"><input type="hidden" name="csrf" value="'+csrf+'"><button>Sign out</button></form><p>Recipient opt-outs cannot be reversed here.</p>')

@router.get("/login")
def login():
    c,client,_,cipher,redirect=settings()
    state=secrets.token_urlsafe(32)
    verifier=secrets.token_urlsafe(48)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    url=c["MCP_OAUTH_ISSUER"].rstrip("/")+"/authorize?"+urlencode({"response_type":"code","client_id":client,"redirect_uri":redirect,"audience":c["MCP_OAUTH_RESOURCE"],"scope":auth.SCOPE+" "+auth.POLICY_SCOPE,"state":state,"code_challenge":challenge,"code_challenge_method":"S256","prompt":"login"})
    response=RedirectResponse(url,status_code=303)
    cookie(response,FLOW,seal({"state":state,"verifier":verifier},cipher),300)
    return headers(response)

@router.get("/callback")
def callback(request:Request):
    c,client,secret,cipher,redirect=settings()
    try:
        flow=unseal(request.cookies.get(FLOW),cipher,300)
        state=request.query_params.get("state","")
        code=request.query_params.get("code","")
        if not hmac.compare_digest(state,flow["state"]) or not 0<len(code)<=4096:
            raise ValueError("Invalid callback")
        data=urlencode({"grant_type":"authorization_code","client_id":client,"client_secret":secret,"code":code,"code_verifier":flow["verifier"],"redirect_uri":redirect}).encode()
        req=URLRequest(c["MCP_OAUTH_ISSUER"].rstrip("/")+"/oauth/token",data=data,headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST")
        with build_opener(NoRedirect()).open(req,timeout=8) as result:
            raw=result.read(65537)
        if len(raw)>65536:
            raise ValueError("Token response too large")
        token=json.loads(raw)["access_token"]
        _,scopes=auth.verify_claims(token)
        if auth.POLICY_SCOPE not in scopes or auth.WRITE_SCOPE in scopes:
            raise ValueError("Operator permission denied")
        value=seal({"token":token,"csrf":secrets.token_urlsafe(32)},cipher)
        if len(value)>3800:
            raise ValueError("Session too large")
        response=RedirectResponse("/operator",status_code=303)
        cookie(response,COOKIE,value,600)
    except Exception:
        response=page("<p>Sign-in failed. Verify the operator application configuration and try again.</p><a href='/operator'>Return</a>")
    response.delete_cookie(FLOW,path="/",secure=True,httponly=True,samesite="lax")
    return headers(response)

async def form(request,cipher):
    session=operator_session(request,cipher)
    if not session:
        raise HTTPException(401,"Operator authentication required")
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        raise HTTPException(415,"Invalid form")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>8192:
            raise HTTPException(413,"Form too large")
        body.extend(chunk)
    try:
        values=parse_qs(body.decode(),strict_parsing=True,max_num_fields=4)
        if any(len(v)!=1 for v in values.values()) or not hmac.compare_digest(values["csrf"][0],session["csrf"]):
            raise ValueError("Invalid form")
        return {k:v[0] for k,v in values.items()}
    except Exception:
        raise HTTPException(403,"Invalid form or CSRF token") from None

@router.post("/policy")
async def policy(request:Request):
    from starlette.concurrency import run_in_threadpool
    _,_,_,cipher,_=settings()
    values=await form(request,cipher)
    chat=values.get("conversation_id","")
    action=values.get("action")
    if set(values)!={"csrf","conversation_id","action"} or not chat.startswith("CLASSIC_2-") or len(chat)>1024 or action not in ("lookup","pause","resume"):
        raise HTTPException(400,"Invalid policy request")
    if action!="lookup" and os.getenv("MCP_POLICY_ADMIN_ENABLED","").lower()!="true":
        raise HTTPException(503,"Policy changes disabled")
    account=os.environ["UNIPILE_ACCOUNT_ID"]
    def operate():
        if not personal_chat(account,chat):
            raise ValueError("Invalid conversation")
        if action!="lookup":
            set_paused(account,chat,action=="pause")
        return block_reason(account,chat)
    try:
        reason=await run_in_threadpool(operate)
    except Exception:
        raise HTTPException(503,"Policy unavailable") from None
    return page("<p>Conversation: "+escape(chat)+"</p><p>Policy: "+escape(reason or "No persistent block recorded")+"</p><p>This status does not authorise sending.</p><a href='/operator'>Return to console</a>")

@router.post("/logout")
async def logout(request:Request):
    _,_,_,cipher,_=settings()
    await form(request,cipher)
    response=RedirectResponse("/operator",status_code=303)
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="lax")
    return headers(response)
