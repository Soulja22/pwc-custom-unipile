"""Controlled test-chat reply delivery. Never retry an ambiguous provider write."""
import json
import os
from urllib.parse import quote
from urllib.request import Request, build_opener
from urllib.error import HTTPError
from conversation_context import NoRedirect, fetch, project, get_context
from reply_eligibility import sending_enabled, scope_allowed, eligibility, validate_text
from reply_ledger import reserve, transition, status_for, authorize_submission
from conversation_policy import block_reason, record_opt_out
from reply_eligibility import OPT_OUT

def submit(account,chat,text):
    if not sending_enabled() or not scope_allowed(chat) or account!=os.getenv("UNIPILE_ACCOUNT_ID"):
        raise ValueError("sending_disabled_or_scope")
    key=os.environ["UNIPILE_API_KEY"]
    path=quote(account,safe="")+"/chats/"+quote(chat,safe="")+"/messages/send"
    req=Request("https://api.unipile.com/v2/"+path,
                data=json.dumps({"text":text}).encode("utf-8"),
                headers={"X-API-KEY":key,"Accept":"application/json","Content-Type":"application/json"},
                method="POST")
    with build_opener(NoRedirect()).open(req,timeout=8) as response:
        raw=response.read(524289)
    if len(raw)>524288:
        raise ValueError("response_too_large")
    result=json.loads(raw)
    if not isinstance(result,dict):
        raise ValueError("invalid_response")
    provider_id=result.get("message_id") or result.get("id")
    if not isinstance(provider_id,str) or not 0<len(provider_id)<=512:
        raise ValueError("missing_provider_id")
    return provider_id

def send_reply(chat,message,text):
    if not sending_enabled() or not scope_allowed(chat):
        return {"status":"blocked","reason":"sending_disabled_or_scope"}
    text=validate_text(text)
    decision=eligibility(chat,message)
    if not decision["eligible"]:
        return {"status":"blocked","reason":decision["reason"]}
    account=os.environ["UNIPILE_ACCOUNT_ID"]
    if not reserve(account,chat,message,text):
        return {"status":"blocked","reason":"reservation_denied"}
    try:
        fresh=get_context(chat,message,20)
        trigger=fresh["trigger"]
        if any(OPT_OUT.search(m["text"]) for m in fresh["recent_messages"] if m["direction"]=="inbound"):
            record_opt_out(account,chat)
        if block_reason(account,chat):
            transition(account,chat,message,"reserved","rejected")
            return {"status":"blocked","reason":"conversation_policy"}
        if (not fresh["webhook_recorded"] or not fresh["provider_verified"] or fresh["newer_outbound_observed"]
            or not any(m["message_id"]==message for m in fresh["recent_messages"])
            or any(m["timestamp"]>trigger["timestamp"] for m in fresh["recent_messages"])
            or not sending_enabled()):
            transition(account,chat,message,"reserved","rejected")
            return {"status":"blocked","reason":"conversation_changed"}
    except Exception:
        transition(account,chat,message,"reserved","rejected")
        return {"status":"blocked","reason":"final_check_failed"}
    try:
        authorized=authorize_submission(account,chat,message)
    except Exception:
        authorized=False
    if not authorized:
        transition(account,chat,message,"reserved","rejected")
        return {"status":"blocked","reason":"submission_authorization_denied"}
    try:
        provider_id=submit(account,chat,text)
    except HTTPError as exc:
        state="rejected" if exc.code in (400,401,403,404,405,422,429) else "uncertain"
        transition(account,chat,message,"reserved",state)
        return {"status":state,"reason":"provider_http_"+str(exc.code)}
    except Exception:
        transition(account,chat,message,"reserved","uncertain")
        return {"status":"uncertain","reason":"provider_write_unconfirmed"}
    if not transition(account,chat,message,"reserved","accepted",provider_id):
        return {"status":"uncertain","reason":"ledger_transition_failed"}
    try:
        raw=fetch(quote(account,safe="")+"/chats/"+quote(chat,safe="")+"/messages/"+quote(provider_id,safe=""))
        sent=project(raw,chat)
        if not sent or sent["direction"]!="outbound" or sent["message_id"]!=provider_id or sent["text"]!=text:
            raise ValueError("verification_mismatch")
        transition(account,chat,message,"accepted","verified",provider_id)
    except Exception:
        return {"status":"accepted","provider_message_id":provider_id,"reason":"readback_unconfirmed"}
    return status_for(account,chat,message)
