"""Read-only eligibility checks for the initial controlled outbound pilot."""
import os
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from conversation_context import fetch, get_context
from reply_ledger import status_for
from conversation_policy import block_reason

SIGNATURE="Dr Daniel Moses\nFounder, Property Wealth Corp."
OPT_OUT=re.compile(r"\b(?:unsubscribe|opt[ -]?out|stop (?:messaging|contacting|sending)|do not contact|don't contact|not interested|leave me alone)\b",re.I)
SENSITIVE=re.compile(r"\b(?:password|bank details|legal advice|financial advice|guaranteed returns|complaint|lawsuit|medical|emergency)\b",re.I)

def sending_enabled():
    return os.getenv("MCP_REPLY_ENABLED","").lower()=="true" and os.getenv("MCP_AUTH_MODE","oauth")=="oauth"

def account_replies_enabled():
    return (os.getenv("MCP_ACCOUNT_REPLY_ENABLED","").lower()=="true"
            and os.getenv("MCP_ACCOUNT_WIDE_ENABLED","").lower()=="true"
            and os.getenv("MCP_ACCOUNT_EVENTS_ENABLED","").lower()=="true")

def scope_allowed(chat):
    return (isinstance(chat,str) and 0<len(chat)<=1024 and chat.startswith("CLASSIC_2-")
            and bool(os.getenv("UNIPILE_ACCOUNT_ID"))
            and (chat==os.getenv("UNIPILE_TEST_CHAT_ID") or account_replies_enabled()))

def validate_text(text):
    if not isinstance(text,str) or not 1<=len(text)<=1800 or not text.endswith("\n\n"+SIGNATURE):
        raise ValueError("invalid_reply_text")
    if not text[:-len(SIGNATURE)].strip():
        raise ValueError("invalid_reply_text")
    if any(ord(c)<32 and c not in "\n\t" for c in text):
        raise ValueError("invalid_reply_text")
    return text

def eligibility(chat,message,*,now=None):
    if not scope_allowed(chat):
        return {"eligible":False,"reason":"outside_test_scope"}
    if not isinstance(message,str) or not 0<len(message)<=512:
        return {"eligible":False,"reason":"invalid_message"}
    account=os.environ["UNIPILE_ACCOUNT_ID"]
    try:
        blocked=block_reason(account,chat)
    except Exception:
        return {"eligible":False,"reason":"policy_unavailable"}
    if blocked:
        return {"eligible":False,"reason":blocked}
    if status_for(account,chat,message)["status"]!="not_reserved":
        return {"eligible":False,"reason":"already_reserved"}
    item=fetch(quote(account,safe="")+"/chats/"+quote(chat,safe=""))
    if not (isinstance(item,dict) and item.get("id")==chat and item.get("provider")=="linkedin"
            and item.get("type")=="1to1" and item.get("is_readonly") is False
            and item.get("restrictions")==[] and item.get("is_archived") is False
            and isinstance(item.get("folders"),list) and "INBOX" in item["folders"]
            and not any(x in item["folders"] for x in ("SPAM","TRASH","JOBS"))):
        return {"eligible":False,"reason":"provider_scope_or_restriction"}
    context=get_context(chat,message,20)
    if not context["webhook_recorded"] or not context["provider_verified"] or context["newer_outbound_observed"]:
        return {"eligible":False,"reason":"unverified_or_answered"}
    trigger=context["trigger"]
    timestamp=datetime.fromisoformat(trigger["timestamp"])
    now=now or datetime.now(timezone.utc)
    if timestamp<now-timedelta(minutes=15) or timestamp>now+timedelta(seconds=30):
        return {"eligible":False,"reason":"stale_trigger"}
    recent=context["recent_messages"]
    if not any(m["message_id"]==message for m in recent) or any(datetime.fromisoformat(m["timestamp"])>timestamp for m in recent):
        return {"eligible":False,"reason":"not_latest_message"}
    if not trigger["text"].strip() or trigger["text_truncated"] or any(m["text_truncated"] for m in recent):
        return {"eligible":False,"reason":"incomplete_text"}
    if any(OPT_OUT.search(m["text"]) for m in recent if m["direction"]=="inbound"):
        return {"eligible":False,"reason":"opt_out_review"}
    if SENSITIVE.search(trigger["text"]):
        return {"eligible":False,"reason":"sensitive_review"}
    return {"eligible":True,"reason":"pilot_checks_passed","sending_enabled":sending_enabled()}
