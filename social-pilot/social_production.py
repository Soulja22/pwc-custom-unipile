"""Conservative new-business Instagram production gate and encrypted delayed sends.

No existing/personal conversations, historical replies, unknown accounts, or
unverified sends. A complete new thread and explicit inbound business intent
are necessary. A human reply holds the conversation. Only metadata and
temporarily encrypted outgoing text are persisted.
"""
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from webhooks import identifier

MARKER = "new-business-enquiries"
DELAY_SECONDS = 60
MAX_REPLY_AGE = 180
AI_SIGNATURE = "Angel | AI assistant to Dr Daniel Moses, Property Wealth Corporation"
BUSINESS = re.compile(r"\b(?:property investment|property invest(?:ing|or)|real estate invest(?:ment|ing)|buy.to.let|rent.to.rent|fractional (?:property|real estate)|property (?:mentorship|coaching|training|course|consultation|business club|wealth)|PWBC|property wealth corporation|property masterclass|investment (?:consultation|mentorship|course)|book (?:a|an|the) (?:property|discovery|introductory) (?:call|consultation))\b",re.I)
INTENT = re.compile(r"\?|(?:\b(?:interested|enquir(?:y|e|ing)|inquir(?:y|e|ing)|learn more|want to|looking (?:to|for)|how (?:can|do|much)|can you|could you|would like|tell me|please|information|details|sign up|join|help me|book|register|start)\b)",re.I)
PERSONAL = re.compile(r"\b(?:family|mum|mom|dad|brother|sister|cousin|auntie|uncle|my wife|my husband|your wife|your husband|your children|your kids|happy birthday|love you|miss you|our friendship|private matter|personal matter|don't reply|do not reply|don't automate|human only|speak to (?:daniel|a human)|talk to (?:daniel|a human)|scam|fraud|complaint|refund|lawsuit|legal dispute)\b",re.I)

def start():
    try:
        dt=datetime.fromisoformat(os.environ["SOCIAL_MCP_PRODUCTION_START"].replace("Z","+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.timestamp()
    except (KeyError,TypeError,ValueError,OverflowError):
        return None

def marker(allowed):
    account=os.getenv("SOCIAL_MCP_PRODUCTION_ACCOUNT","")
    if not account.startswith("acc_") or "*" in account or start() is None:
        return None
    # Production may only cover the explicitly provisioned Instagram account.
    if not any(p=="instagram" and a==account and c!=MARKER for p,a,c in allowed):
        return None
    return ("instagram",account,MARKER)

def production_key(allowed,key):
    m=marker(allowed)
    return bool(m and m in allowed and key not in allowed and key[:2]==m[:2]
                and key[2]!=MARKER and "*" not in key[2])

def candidate(text):
    return isinstance(text,str) and 0<len(text)<=6000 and bool(BUSINESS.search(text) and INTENT.search(text)) and not PERSONAL.search(text)

def permitted_chat(raw,key,canonical):
    try:
        denied=json.loads(os.getenv("SOCIAL_MCP_PERSONAL_IDS_JSON","[]"))
        if not isinstance(denied,list) or any(not isinstance(x,str) for x in denied):
            return False
    except (TypeError,ValueError):
        return False
    user=raw.get("user")
    if not isinstance(user,dict) or not isinstance(raw.get("user_id"),str) or user.get("id")!=raw["user_id"]:
        return False
    return (raw.get("is_archived") is False and raw.get("muted_until") is False
            and not raw.get("restrictions") and user.get("type")=="individual"
            and not any(x in denied for x in (key[2],canonical,raw["user_id"],user.get("public_identifier"))))

def ledger_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS social_reply_ledger (
        provider TEXT NOT NULL, account TEXT NOT NULL, chat TEXT NOT NULL, message_id TEXT NOT NULL,
        state TEXT NOT NULL, provider_message_id TEXT,
        PRIMARY KEY(provider,account,chat,message_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_delayed_replies (
        provider TEXT NOT NULL,account TEXT NOT NULL,chat TEXT NOT NULL,message_id TEXT NOT NULL,
        encrypted BLOB NOT NULL,due REAL NOT NULL,deadline REAL NOT NULL,
        PRIMARY KEY(provider,account,chat,message_id))""")

def active_subscription(conn,key):
    m=(key[0],key[1],MARKER)
    try:
        return bool(conn.execute("""SELECT 1 FROM social_subscriptions WHERE provider=? AND account=?
            AND chat=? AND active=1 AND expires>?""",m+(time.time(),)).fetchone())
    except sqlite3.Error:
        return False

def accepted_record(conn,event,settings):
    key=(event.provider,event.account,event.conversation)
    if not production_key(settings[2],key):
        return key in settings[2] and key[2]!=MARKER
    when=event.occurred_at.timestamp()
    if not start()<=when<=time.time()+60 or when<time.time()-900:
        return False
    known=conn.execute("""SELECT 1 FROM events WHERE provider=? AND account=? AND chat=? AND
        direction='inbound' LIMIT 1""",key).fetchone()
    if event.direction=="outbound":
        return bool(known)
    return active_subscription(conn,key) and bool(event.business_candidate or known)

def history_allowed(settings,key,raw_chat,canonical,raw_history,projected,trigger):
    if not production_key(settings[2],key) or not permitted_chat(raw_chat,key,canonical):
        return False
    # Never infer eligibility from a partial history or the unreliable created_at.
    if "next_cursor" not in raw_history or raw_history.get("next_cursor") or len(projected)!=len(raw_history["data"]) or not projected:
        return False
    try:
        stamp=lambda x: datetime.fromisoformat(x.replace("Z","+00:00")).timestamp()
        t=stamp(trigger["timestamp"])
        if not start()<=t<=time.time() or time.time()-t>MAX_REPLY_AGE:
            return False
        if abs(stamp(raw_chat["last_message_timestamp"])-t)>1:
            return False
        if any(stamp(m["timestamp"])<start() or m["text_truncated"] or not m["text"].strip()
               or PERSONAL.search(m["text"]) or m["text"].startswith("Unsupported message type:")
               for m in projected):
            return False
    except (KeyError,TypeError,ValueError,OverflowError):
        return False
    if not any(m["direction"]=="inbound" and candidate(m["text"]) for m in projected):
        return False
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        if not active_subscription(conn,key):
            return False
        sent={r[0] for r in conn.execute("""SELECT provider_message_id FROM social_reply_ledger
            WHERE provider=? AND account=? AND chat=? AND state='verified'""",key) if r[0]}
        # A single manual outbound, even if older than this message, holds the
        # thread. Prior AI replies must be verifiably ours, never inferred.
        if any(m["direction"]=="outbound" and m["message_id"] not in sent for m in projected):
            return False
        if conn.execute("""SELECT 1 FROM social_reply_ledger WHERE provider=? AND account=? AND chat=?
            AND state IN ('uncertain','accepted','submitting','reserved') AND message_id<>?""",
            key+(trigger["message_id"],)).fetchone():
            return False
    return True

def enabled():
    return os.getenv("SOCIAL_MCP_PRODUCTION_SENDING_ENABLED")=="true"

def queue_reply(settings,key,mid,text,context):
    from social_events import cipher
    stamp=datetime.fromisoformat(context["timestamp"]).timestamp()
    due=stamp+DELAY_SECONDS
    deadline=stamp+MAX_REPLY_AGE
    if not enabled() or time.time()>deadline:
        return {"status":"blocked","reason":"production_disabled_or_stale"}
    if AI_SIGNATURE not in text:
        text=text.strip()+"\n\n"+AI_SIGNATURE
    if len(text)>1800:
        return {"status":"blocked","reason":"reply_too_long_with_disclosure"}
    encrypted=cipher().encrypt(text.encode("utf-8"))
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            state=conn.execute("""SELECT state FROM events WHERE provider=? AND account=? AND chat=?
                AND message_id=? AND direction='inbound'""",key+(mid,)).fetchone()
            if state!=("pending_context",) or not active_subscription(conn,key):
                return {"status":"blocked","reason":"conversation_changed"}
            if conn.execute("""SELECT 1 FROM social_reply_ledger WHERE provider=? AND account=? AND chat=?
                AND (message_id=? OR state IN ('queued','reserved','submitting','uncertain','accepted'))""",key+(mid,)).fetchone():
                return {"status":"blocked","reason":"duplicate_or_unresolved_attempt"}
            conn.execute("INSERT INTO social_reply_ledger VALUES (?,?,?,?,'queued',NULL)",key+(mid,))
            conn.execute("INSERT INTO social_delayed_replies VALUES (?,?,?,?,?,?,?)",key+(mid,encrypted,due,deadline))
    return {"status":"queued","not_before":datetime.fromtimestamp(due).astimezone().isoformat(),
            "message_id":mid,"note":"Server will recheck latest message, manual takeover and policy before sending. Queued is not sent."}

def tick(settings):
    from social_events import cipher
    import social_messaging as messaging
    if not settings or not settings[1].exists():
        return
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        now=time.time()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row=conn.execute("""SELECT provider,account,chat,message_id,encrypted,due,deadline
                FROM social_delayed_replies ORDER BY due LIMIT 1""").fetchone()
            if not row:
                return
            key=row[:3]; mid=row[3]
            if not enabled() or not production_key(settings[2],key) or now>row[6] or not active_subscription(conn,key):
                conn.execute("""UPDATE social_reply_ledger SET state='rejected' WHERE provider=? AND account=?
                    AND chat=? AND message_id=? AND state='queued'""",key+(mid,))
                conn.execute("DELETE FROM social_delayed_replies WHERE provider=? AND account=? AND chat=? AND message_id=?",key+(mid,))
                return
            if now<row[5]:
                return
            claimed=conn.execute("""UPDATE social_reply_ledger SET state='reserved' WHERE provider=? AND account=?
                AND chat=? AND message_id=? AND state='queued'""",key+(mid,)).rowcount==1
            conn.execute("DELETE FROM social_delayed_replies WHERE provider=? AND account=? AND chat=? AND message_id=?",key+(mid,))
        if not claimed:
            return
    try:
        text=cipher().decrypt(row[4]).decode("utf-8")
        result=messaging.send_reply(settings,{"provider":key[0],"conversation_id":key[2],
                    "message_id":mid,"text":text},_queued=True)
        import logging
        logging.getLogger("uvicorn.error").info("social_production reply outcome=%s",result.get("status"))
    finally:
        # Crash/ambiguous submission stays reserved/submitting/uncertain; never
        # repeat a write. A rejected preflight can be closed without retry.
        messaging.transition(settings,key,mid,"reserved","rejected")

def health(settings):
    out={"production_configured":bool(settings and marker(settings[2]) in settings[2]),
         "production_sending_enabled":enabled(), "production_subscription_active":False,
         "production_queued":0,"production_verified_replies":0,"production_reply_delay_seconds":DELAY_SECONDS}
    if settings and settings[1].exists() and out["production_configured"]:
        with closing(sqlite3.connect(settings[1],timeout=2)) as conn:
            ledger_schema(conn)
            m=marker(settings[2])
            out["production_subscription_active"]=active_subscription(conn,m)
            out["production_queued"]=conn.execute("SELECT count(*) FROM social_delayed_replies").fetchone()[0]
            exact=[k[2] for k in settings[2] if k[:2]==m[:2] and k[2]!=MARKER]
            if exact:
                out["production_verified_replies"]=conn.execute("SELECT count(*) FROM social_reply_ledger WHERE provider=? AND account=? AND state='verified' AND chat NOT IN ("+",".join("?" for _ in exact)+")",m[:2]+tuple(exact)).fetchone()[0]
    return out
