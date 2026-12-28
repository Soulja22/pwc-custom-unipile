"""Conservative new-business Instagram production gate and encrypted delayed sends.

No existing/personal conversations except explicitly enrolled prior test threads.
No historical replay, unknown accounts or unverified sends. A complete new thread
or verified enrolled business window and explicit business intent are necessary.
A human reply holds the conversation. Only metadata and
temporarily encrypted outgoing text are persisted.
"""
import json
import os
import re
import sqlite3
import logging
from urllib.error import HTTPError
import time
from contextlib import closing
from datetime import datetime
from webhooks import identifier

MARKER = "new-business-enquiries"
DELAY_SECONDS = 60
MAX_REPLY_AGE = 180
PWC_SIGNATURE = "Dr Daniel Moses\nProperty Wealth Corporation"
LEGACY_SIGNATURE = "Angel | AI assistant to Dr Daniel Moses, Property Wealth Corporation"
ACCEPTED_FOLDERS = frozenset({"INBOX","INBOX_INSTAGRAM_GENERAL","INBOX_INSTAGRAM_PRIMARY"})
log = logging.getLogger("uvicorn.error")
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

def enrollment(key):
    """One explicitly operator-enrolled pilot, not a general historical override."""
    try:
        records=json.loads(os.getenv("SOCIAL_MCP_ENROLLED_PILOTS_JSON","[]"))
        if not isinstance(records,list):
            return None
        matches=[r for r in records if isinstance(r,list) and len(r)==8 and tuple(r[:3])==key]
        if len(matches)!=1:
            return None
        r=matches[0]
        if not all(isinstance(x,str) and x and "*" not in x for x in r) or r[0]!="instagram":
            return None
        a=datetime.fromisoformat(r[6].replace("Z","+00:00"))
        b=datetime.fromisoformat(r[7].replace("Z","+00:00"))
        if a.tzinfo is None or b.tzinfo is None or not a.timestamp()<start()<=b.timestamp():
            return None
        return {"canonical":r[3],"participant":r[4],"anchor":r[5],
                "anchor_at":a.timestamp(),"enrolled_at":b.timestamp()}
    except (TypeError,ValueError,OverflowError,KeyError):
        return None

def production_key(allowed,key):
    m=marker(allowed)
    return bool(m and m in allowed and key[:2]==m[:2] and key[2]!=MARKER
                and "*" not in key[2] and (key not in allowed or enrollment(key)))

def candidate(text):
    return isinstance(text,str) and 0<len(text)<=6000 and bool(BUSINESS.search(text) and INTENT.search(text)) and not PERSONAL.search(text)

def chat_state(raw):
    folders=raw.get("folders")
    restrictions=raw.get("restrictions",[])
    if not isinstance(folders,list) or not folders or not all(isinstance(x,str) for x in folders):
        return "excluded"
    if not isinstance(restrictions,list) or not all(isinstance(x,str) for x in restrictions):
        return "excluded"
    f=set(folders)
    if f=={"PENDING"} and set(restrictions)<={"send_message"}:
        return "pending"
    if f<=ACCEPTED_FOLDERS and not restrictions:
        return "accepted"
    return "excluded"

def permitted_chat(raw,key,canonical,allow_pending=False):
    try:
        denied=json.loads(os.getenv("SOCIAL_MCP_PERSONAL_IDS_JSON","[]"))
        if not isinstance(denied,list) or any(not isinstance(x,str) for x in denied):
            return False
        denied={x.strip().lstrip("@").casefold() for x in denied}
    except (TypeError,ValueError):
        return False
    user=raw.get("user")
    if not isinstance(user,dict) or not isinstance(raw.get("user_id"),str) or user.get("id")!=raw["user_id"]:
        return False
    enrolled=enrollment(key)
    if enrolled and (canonical!=enrolled["canonical"] or raw["user_id"]!=enrolled["participant"]
                     or chat_state(raw)!="accepted"):
        return False
    identities=(key[2],canonical,raw["user_id"],user.get("public_identifier"))
    return (raw.get("is_archived") is False and raw.get("muted_until") is False
            and (chat_state(raw)=="accepted" or (allow_pending and chat_state(raw)=="pending"))
            and user.get("type")=="individual"
            and not any(isinstance(x,str) and x.strip().lstrip("@").casefold() in denied for x in identities))

def history_complete(history,projected):
    # Unipile's cursor pagination omits next_cursor on its final page.
    # An opaque nonempty cursor, malformed cursor/count, or filtered message
    # means we cannot prove the entire new conversation is available.
    data=history.get("data")
    cursor=history.get("next_cursor")
    total=history.get("total_count")
    return (isinstance(data,list) and bool(data) and (cursor is None or cursor=="")
            and len(projected)==len(data) and len({m["message_id"] for m in projected})==len(projected)
            and (total is None or (type(total) is int and total==len(data))))

def ledger_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS social_reply_ledger (
        provider TEXT NOT NULL, account TEXT NOT NULL, chat TEXT NOT NULL, message_id TEXT NOT NULL,
        state TEXT NOT NULL, provider_message_id TEXT,
        PRIMARY KEY(provider,account,chat,message_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_delayed_replies (
        provider TEXT NOT NULL,account TEXT NOT NULL,chat TEXT NOT NULL,message_id TEXT NOT NULL,
        encrypted BLOB NOT NULL,due REAL NOT NULL,deadline REAL NOT NULL,
        PRIMARY KEY(provider,account,chat,message_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_request_acceptance (
        provider TEXT NOT NULL,account TEXT NOT NULL,chat TEXT NOT NULL,
        message_id TEXT NOT NULL,participant TEXT NOT NULL,state TEXT NOT NULL,
        PRIMARY KEY(provider,account,chat))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_production_diagnostics (
        provider TEXT NOT NULL,account TEXT NOT NULL,chat TEXT NOT NULL,message_id TEXT NOT NULL,
        state TEXT NOT NULL,reason TEXT NOT NULL,updated REAL NOT NULL,
        PRIMARY KEY(provider,account,chat,message_id))""")

def diagnostic(settings,key,mid,state,reason):
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        with conn:
            conn.execute("INSERT OR REPLACE INTO social_production_diagnostics VALUES (?,?,?,?,?,?,?)",
                         key+(mid,state,reason,time.time()))
    log.info("social_production diagnostic state=%s reason=%s",state,reason)

def get_diagnostic(settings,key,mid):
    if not settings or not settings[1].exists():
        return None
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        row=conn.execute("""SELECT state,reason FROM social_production_diagnostics WHERE
            provider=? AND account=? AND chat=? AND message_id=?""",key+(mid,)).fetchone()
    return {"state":row[0],"reason":row[1]} if row else None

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
    enrolled=enrollment(key)
    earliest=enrolled["enrolled_at"] if enrolled else start()
    if not earliest<=when<=time.time()+60 or when<time.time()-900:
        return False
    known=conn.execute("""SELECT 1 FROM events WHERE provider=? AND account=? AND chat=? AND
        direction='inbound' LIMIT 1""",key).fetchone()
    if event.direction=="outbound":
        return bool(known)
    return active_subscription(conn,key) and bool(event.business_candidate or known)

def readback_reason(raw_chat,projected,trigger):
    """Distinguish confirmed newer turns from missing/inconsistent API history.
    Never synthesize history by appending a webhook or retry a provider write.
    """
    try:
        stamp=lambda x: datetime.fromisoformat(x.replace("Z","+00:00")).timestamp()
        t=stamp(trigger["timestamp"])
        newer=[m for m in projected if stamp(m["timestamp"])>t]
        if any(m["direction"]=="outbound" and stamp(m["timestamp"])>=t for m in projected):
            return "human_takeover"
        if newer:
            return "superseded_message"
        matches=[m for m in projected if m["message_id"]==trigger["message_id"]]
        if not matches:
            return "trigger_missing_from_history"
        if (len(matches)!=1 or matches[0]!=trigger
            or sum(stamp(m["timestamp"])>=t for m in projected)!=1):
            return "message_history_inconsistent"
        if abs(stamp(raw_chat["last_message_timestamp"])-t)>1:
            return "latest_message_not_verified"
        return None
    except (KeyError,TypeError,ValueError,OverflowError):
        return "history_schema_invalid"

def history_reason(settings,key,raw_chat,canonical,raw_history,projected,trigger,allow_pending=False):
    if not production_key(settings[2],key) or not permitted_chat(raw_chat,key,canonical,allow_pending):
        return "chat_excluded"
    if not history_complete(raw_history,projected):
        return "history_incomplete"
    try:
        stamp=lambda x: datetime.fromisoformat(x.replace("Z","+00:00")).timestamp()
        t=stamp(trigger["timestamp"])
        enrolled=enrollment(key)
        earliest=enrolled["enrolled_at"] if enrolled else start()
        if not earliest<=t<=time.time() or time.time()-t>MAX_REPLY_AGE:
            return "stale_message"
        if abs(stamp(raw_chat["last_message_timestamp"])-t)>1:
            return "latest_message_not_verified"
        floor=enrolled["anchor_at"] if enrolled else start()
        if any(stamp(m["timestamp"])<floor for m in projected):
            return "historical_conversation"
        if enrolled and (not projected or projected[0]["message_id"]!=enrolled["anchor"]
            or projected[0]["direction"]!="inbound"
            or abs(stamp(projected[0]["timestamp"])-floor)>0.001):
            return "enrolled_business_anchor_missing"
        if any(m["text_truncated"] or not m["text"].strip() or PERSONAL.search(m["text"])
               or m["text"].startswith("Unsupported message type:") for m in projected):
            return "personal_or_unsupported_content"
    except (KeyError,TypeError,ValueError,OverflowError):
        return "history_schema_invalid"
    if not any(m["direction"]=="inbound" and candidate(m["text"]) for m in projected):
        return "no_verified_business_intent"
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        if not active_subscription(conn,key):
            return "subscription_inactive"
        sent={r[0] for r in conn.execute("""SELECT provider_message_id FROM social_reply_ledger
            WHERE provider=? AND account=? AND chat=? AND state='verified'""",key) if r[0]}
        if any(m["direction"]=="outbound" and m["message_id"] not in sent for m in projected):
            return "human_takeover"
        if conn.execute("""SELECT 1 FROM social_reply_ledger WHERE provider=? AND account=? AND chat=?
            AND state IN ('uncertain','accepted','submitting','reserved') AND message_id<>?""",
            key+(trigger["message_id"],)).fetchone():
            return "unresolved_reply_attempt"
    return None

def history_allowed(settings,key,raw_chat,canonical,raw_history,projected,trigger,allow_pending=False):
    return history_reason(settings,key,raw_chat,canonical,raw_history,projected,trigger,allow_pending) is None

def acceptance_state(settings,key):
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        return conn.execute("""SELECT participant,state FROM social_request_acceptance WHERE
            provider=? AND account=? AND chat=?""",key).fetchone()

def reserve_acceptance(settings,key,mid,participant):
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row=conn.execute("""SELECT state FROM events WHERE provider=? AND account=? AND chat=?
                AND message_id=? AND direction='inbound'""",key+(mid,)).fetchone()
            if row!=("pending_context",) or not enabled() or not active_subscription(conn,key):
                return False
            return conn.execute("""INSERT OR IGNORE INTO social_request_acceptance
                VALUES (?,?,?,?,?,'submitting')""",key+(mid,participant)).rowcount==1

def acceptance_transition(settings,key,state):
    with closing(sqlite3.connect(settings[1],timeout=3)) as conn:
        ledger_schema(conn)
        with conn:
            conn.execute("""UPDATE social_request_acceptance SET state=? WHERE provider=? AND account=? AND chat=?""",
                         (state,)+key)

def prepare_event(settings,key,mid,stamp,attempts=0):
    """Only the authenticated native-event worker may accept a new request.
    Read-only MCP tools never mutate inboxes. POST once; retries are read-only.
    On technical failure notify the same agent with metadata, never a reply.
    """
    import social_messaging as messaging
    args={"provider":key[0],"conversation_id":key[2],"message_id":mid,"limit":20}
    def finish(state,reason):
        diagnostic(settings,key,mid,state,reason)
        return state
    age=time.time()-datetime.fromisoformat(stamp).timestamp()
    if not enabled():
        return finish("skipped","production_disabled")
    if age<0 or age>MAX_REPLY_AGE:
        return finish("failed","preflight_expired")
    try:
        ctx=messaging.get_context(settings,args,_allow_pending=True)
    except HTTPError as exc:
        reason="provider_http_"+str(exc.code)
        return finish("retry" if age<90 and attempts<8 and (exc.code in (404,408,429) or exc.code>=500) else "failed",reason)
    except (OSError,TimeoutError):
        return finish("retry" if age<90 and attempts<8 else "failed","provider_read_unavailable")
    except Exception:
        return finish("failed","preflight_unavailable")
    if not ctx.get("draft_eligible") or not ctx.get("production_eligible"):
        reason=ctx.get("reason") or ("human_takeover" if ctx.get("newer_outbound_observed") else "ineligible")
        if reason in ("latest_message_not_verified","trigger_missing_from_history",
                      "message_history_inconsistent","history_temporarily_empty","inbox_state_inconsistent"):
            # Only read again, with a bounded deadline. No provider write is
            # attempted on missing or inconsistent message history.
            return finish("retry" if age<90 and attempts<10 else "failed",reason)
        if reason in ("history_schema_invalid","chat_schema_invalid","subscription_inactive","inbox_identity_mismatch"):
            return finish("failed",reason)
        return finish("skipped",reason)
    prior=acceptance_state(settings,key)
    participant=ctx.get("_participant_id")
    if prior and prior[0]!=participant:
        return finish("failed","request_identity_changed")
    if not ctx.get("request_pending"):
        if prior and prior[1]!="verified":
            acceptance_transition(settings,key,"verified")
        return finish("ready","request_accepted_verified" if prior else "inbox_ready")
    if not candidate(ctx.get("trigger",{}).get("text")):
        return finish("skipped","pending_request_not_explicit_business")
    if not participant or not ctx.get("canonical_chat_id"):
        return finish("failed","request_identity_unverified")
    if prior:
        # Never retry the accept POST, even after a crash or ambiguous timeout.
        if prior[1]=="rejected":
            return finish("failed","request_accept_rejected")
        if age<90 and attempts<8:
            return finish("retry","request_accept_readback_pending")
        return finish("failed","request_accept_readback_unconfirmed")
    if not reserve_acceptance(settings,key,mid,participant):
        return finish("skipped","request_changed_before_accept")
    try:
        fresh=messaging.get_context(settings,args,_allow_pending=True)
        if (not fresh.get("production_eligible") or not fresh.get("draft_eligible")
            or fresh.get("_participant_id")!=participant or not fresh.get("request_pending")
            or fresh.get("canonical_chat_id")!=ctx["canonical_chat_id"]):
            acceptance_transition(settings,key,"rejected")
            return finish("skipped","request_changed_before_accept")
    except Exception:
        acceptance_transition(settings,key,"rejected")
        return finish("failed","request_accept_final_check_failed")
    try:
        messaging.accept_pending(settings,key,fresh["canonical_chat_id"])
        acceptance_transition(settings,key,"accepted")
    except HTTPError as exc:
        # Only definite rejections close the attempt; ambiguous errors are
        # followed by bounded readback, never another POST.
        if exc.code in (400,401,403,405,422):
            acceptance_transition(settings,key,"rejected")
            return finish("failed","request_accept_http_"+str(exc.code))
        acceptance_transition(settings,key,"uncertain")
    except Exception:
        acceptance_transition(settings,key,"uncertain")
    return finish("retry","request_accept_readback_pending")

def enabled():
    return os.getenv("SOCIAL_MCP_PRODUCTION_SENDING_ENABLED")=="true"

NAME_PART=re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*\Z",re.UNICODE)
NON_PERSONAL_NAMES=frozenset({"hi","hello","hey","there","friend","sir","madam","team","admin","support",
    "property","wealth","corporation","real","estate","business","investment","investments","investor","group",
    "limited","ltd","llc","inc","corp","company","club","official","agency","consulting","solutions","services",
    "enterprise","enterprises","holdings","foundation","studio","media","global","uk","nigeria","account",
    "unknown","private","anonymous","user","instagram","doctor","dr","mr","mrs","ms","miss","prof","professor"})
SELF_NAME=re.compile(r"(?:^|[.!?\n]\s*|,\s*)(?:my (?:first )?name is|please call me)\s+([^\W\d_]+(?:[-'’][^\W\d_]+)*)(?=[\s,.!?;:]|$)",re.I)
GREETING_LINE=re.compile(r"^(?:hi|hello|hey|good morning|good afternoon|good evening)(?:[ \t]+[^\r\n,!?]{1,80})?[,!]?\s*$",re.I)

def usable_name(value):
    if not isinstance(value,str):
        return None
    value=value.strip()
    if not 2<=len(value)<=32 or not NAME_PART.fullmatch(value) or value.casefold() in NON_PERSONAL_NAMES:
        return None
    return value.title() if value.isupper() or value.islower() else value

def recipient_first_name(raw_chat,messages):
    """Best available name supplied by the participant or their profile.
    Never turn a username or a company label into a purported first name.
    This is a greeting preference, not verification of legal identity.
    """
    user=raw_chat.get("user")
    if not isinstance(user,dict) or user.get("type")!="individual" or user.get("id")!=raw_chat.get("user_id"):
        return None
    explicit=[]
    for msg in messages:
        if msg.get("direction")=="inbound" and isinstance(msg.get("text"),str):
            for match in SELF_NAME.finditer(msg["text"]):
                name=usable_name(match.group(1))
                if name:
                    explicit.append(name)
    if explicit:
        return explicit[-1] if len({x.casefold() for x in explicit})==1 else None
    first=usable_name(user.get("first_name"))
    if first:
        return first
    display=user.get("display_name")
    if not isinstance(display,str) or len(display)>100:
        return None
    handle=user.get("public_identifier")
    if isinstance(handle,str) and display.strip().casefold()==handle.strip().lstrip("@").casefold():
        return None
    parts=display.split()
    while parts and parts[0].rstrip(".").casefold() in {"dr","mr","mrs","ms","miss","prof","professor"}:
        parts.pop(0)
    # A single display word may be a brand; require an explicit first name
    # or self-introduction in that case. For full names reject brand terms.
    if not 2<=len(parts)<=5 or any(not usable_name(part) for part in parts):
        return None
    return usable_name(parts[0])

def greeting_reply(text,first_name=None):
    """Apply a consistent standalone greeting without altering the body."""
    body=text.strip()
    first=usable_name(first_name)
    greeting="Hi "+first+"," if first else "Hello,"
    lines=body.splitlines()
    if lines and GREETING_LINE.fullmatch(lines[0].strip()):
        body="\n".join(lines[1:]).strip()
    return greeting+"\n\n"+body if body else greeting

def signed_reply(text):
    text=text.strip()
    # Normalise an old generated footer during the coordinated rollout.
    # Do not remove substantive or truthful content from the reply.
    if text.endswith(LEGACY_SIGNATURE):
        text=text[:-len(LEGACY_SIGNATURE)].rstrip()
    if text.endswith(PWC_SIGNATURE):
        return text
    return text+"\n\n"+PWC_SIGNATURE

def queue_reply(settings,key,mid,text,context):
    from social_events import cipher
    stamp=datetime.fromisoformat(context["timestamp"]).timestamp()
    due=stamp+DELAY_SECONDS
    deadline=stamp+MAX_REPLY_AGE
    if not enabled() or time.time()>deadline:
        return {"status":"blocked","reason":"production_disabled_or_stale"}
    text=signed_reply(greeting_reply(text,context.get("recipient_first_name")))
    if len(text)>1800:
        return {"status":"blocked","reason":"reply_too_long_with_signature"}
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
         "production_queued":0,"production_verified_replies":0,"production_reply_delay_seconds":DELAY_SECONDS,
         "production_auto_accept_enabled":enabled(),
         "production_requests_accepted":0,"production_preflight_failures":0,
         "production_preflight_skips":0,"production_recent_diagnostics":{}}
    if settings and settings[1].exists() and out["production_configured"]:
        with closing(sqlite3.connect(settings[1],timeout=2)) as conn:
            ledger_schema(conn)
            m=marker(settings[2])
            out["production_subscription_active"]=active_subscription(conn,m)
            out["production_queued"]=conn.execute("SELECT count(*) FROM social_delayed_replies").fetchone()[0]
            out["production_requests_accepted"]=conn.execute("SELECT count(*) FROM social_request_acceptance WHERE state='verified'").fetchone()[0]
            out["production_preflight_failures"]=conn.execute("SELECT count(*) FROM social_production_diagnostics WHERE state='failed'").fetchone()[0]
            out["production_preflight_skips"]=conn.execute("SELECT count(*) FROM social_production_diagnostics WHERE state='skipped'").fetchone()[0]
            out["production_recent_diagnostics"]={r[0]+":"+r[1]:r[2] for r in conn.execute(
                """SELECT state,reason,count(*) FROM social_production_diagnostics WHERE updated>?
                GROUP BY state,reason""",(time.time()-86400,))}
            exact=[k[2] for k in settings[2] if k[:2]==m[:2] and k[2]!=MARKER]
            if exact:
                out["production_verified_replies"]=conn.execute("SELECT count(*) FROM social_reply_ledger WHERE provider=? AND account=? AND state='verified' AND chat NOT IN ("+",".join("?" for _ in exact)+")",m[:2]+tuple(exact)).fetchone()[0]
    return out
