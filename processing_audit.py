"""Metadata-only processing audit and read-only provider reconciliation."""
import hashlib
import json
import logging
import os
import re
from urllib.parse import quote
from database import connection

LOG = logging.getLogger(__name__)
TOOLS = {"pwc_get_conversation_context", "pwc_get_conversation_policy",
         "pwc_validate_reply_eligibility", "pwc_get_reply_status",
         "pwc_send_conversation_reply"}
SAFE = re.compile(r"^[a-z][a-z0-9_]{0,79}$")

def migrate_audit():
    with connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(7620261215)")
        c.execute("""CREATE TABLE IF NOT EXISTS pwc_processing_audit (
            account_id text NOT NULL, conversation_id text NOT NULL,
            message_id text NOT NULL, stage text NOT NULL, outcome text NOT NULL,
            observed_at timestamptz NOT NULL DEFAULT now())""")
        c.execute("""CREATE INDEX IF NOT EXISTS pwc_audit_message
            ON pwc_processing_audit(account_id,message_id,observed_at DESC)""")
        c.execute("INSERT INTO pwc_schema_migrations(version) VALUES (6) ON CONFLICT DO NOTHING")

def outcome_code(name, response):
    result = response.get("result", {})
    if response.get("error"):
        return "rpc_error"
    if result.get("isError"):
        return "tool_error"
    try:
        obj = json.loads(result["content"][0]["text"])
        if name == "pwc_get_conversation_context":
            return "context_verified" if obj.get("provider_verified") and obj.get("webhook_recorded") else "context_unverified"
        if name == "pwc_get_conversation_policy":
            return "policy_clear" if obj.get("policy_clear") is True else "policy_blocked"
        code = obj.get("reason") or obj.get("status")
        return code if isinstance(code,str) and SAFE.fullmatch(code) else "unknown_outcome"
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return "unknown_outcome"

def observe(req, response):
    """Only record calls against an authenticated, previously recorded inbound event."""
    if not isinstance(req,dict) or req.get("method") != "tools/call":
        return
    params = req.get("params")
    if not isinstance(params,dict) or params.get("name") not in TOOLS:
        return
    args = params.get("arguments")
    if not isinstance(args,dict):
        return
    chat, message = args.get("conversation_id"), args.get("message_id")
    if not isinstance(chat,str) or not chat.startswith("CLASSIC_2-") or len(chat)>1024:
        return
    if not isinstance(message,str) or not 0<len(message)<=512:
        return
    account = os.getenv("UNIPILE_ACCOUNT_ID")
    if not account:
        return
    code = outcome_code(params["name"], response)
    try:
        with connection() as c:
            c.execute("""INSERT INTO pwc_processing_audit(account_id,conversation_id,message_id,stage,outcome)
                SELECT %s,%s,%s,%s,%s WHERE EXISTS (
                SELECT 1 FROM pwc_webhook_events WHERE account_id=%s AND conversation_id=%s
                AND message_id=%s AND direction='inbound')""",
                (account,chat,message,params["name"],code,account,chat,message))
    except Exception:
        LOG.warning("Processing audit persistence failed")

def reconcile_one():
    """Read back accepted/uncertain writes only when a provider ID is known.
    Never submit a message or release an ambiguous reservation."""
    from conversation_context import fetch, project
    account = os.getenv("UNIPILE_ACCOUNT_ID")
    if not account:
        return
    with connection() as c:
        row = c.execute("""SELECT conversation_id,inbound_message_id,provider_message_id,reply_sha256
            FROM pwc_reply_attempts WHERE account_id=%s AND status IN ('accepted','uncertain')
            AND provider_message_id IS NOT NULL AND updated_at<now()-interval '60 seconds'
            ORDER BY updated_at LIMIT 1""",(account,)).fetchone()
        if not row:
            return
        chat,message,provider,digest = row
        c.execute("""UPDATE pwc_reply_attempts SET updated_at=now()
            WHERE account_id=%s AND inbound_message_id=%s AND status IN ('accepted','uncertain')""",
            (account,message))
    try:
        raw = fetch(quote(account,safe="")+"/chats/"+quote(chat,safe="")+"/messages/"+quote(provider,safe=""))
        sent = project(raw,chat)
        if not sent or sent["direction"]!="outbound" or sent["message_id"]!=provider:
            return
        if hashlib.sha256(sent["text"].encode("utf-8")).hexdigest()!=digest:
            return
        with connection() as c:
            c.execute("""UPDATE pwc_reply_attempts SET status='verified',updated_at=now()
                WHERE account_id=%s AND conversation_id=%s AND inbound_message_id=%s
                AND provider_message_id=%s AND reply_sha256=%s AND status IN ('accepted','uncertain')""",
                (account,chat,message,provider,digest))
    except Exception:
        LOG.warning("Reply reconciliation readback unavailable")

def diagnostics():
    account = os.getenv("UNIPILE_ACCOUNT_ID")
    with connection() as c:
        rows=c.execute("""SELECT count(*) FILTER (WHERE r.status='verified'),
          count(*) FILTER (WHERE r.status IN ('reserved','accepted','uncertain')),
          count(*) FILTER (WHERE r.status IS NULL AND d.delivered_at IS NOT NULL
            AND d.delivered_at<now()-interval '2 minutes' AND
            (s.last_outbound_at IS NULL OR s.last_outbound_at<e.occurred_at)
            AND s.last_inbound_at=e.occurred_at)
          FROM (SELECT DISTINCT ON (message_id) message_id,conversation_id,occurred_at
            FROM pwc_webhook_events WHERE account_id=%s AND direction='inbound'
            AND left(conversation_id,10)='CLASSIC_2-' AND occurred_at>now()-interval '24 hours'
            ORDER BY message_id,occurred_at DESC) e
          JOIN pwc_conversation_state s ON s.account_id=%s AND s.conversation_id=e.conversation_id
          LEFT JOIN pwc_reply_attempts r ON r.account_id=%s AND r.inbound_message_id=e.message_id
          LEFT JOIN LATERAL (SELECT max(delivered_at) delivered_at FROM pwc_mcp_deliveries
            WHERE account_id=%s AND message_id=e.message_id) d ON true""",
            (account,account,account,account)).fetchone()
        recent=c.execute("""SELECT count(*) FROM pwc_processing_audit WHERE account_id=%s
            AND observed_at>now()-interval '24 hours'""",(account,)).fetchone()
    return {"audit_ready":True,"verified_replies_24h":rows[0],
            "unresolved_attempts_24h":rows[1],"unanswered_delivered_events_24h":rows[2],
            "recorded_tool_outcomes_24h":recent[0]}
