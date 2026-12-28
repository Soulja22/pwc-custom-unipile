"""Durable, exact-scope native MCP event delivery, metadata only.

No provider requests or message sending. The HTTPS callback host must be
approved independently, and callback secrets are encrypted at rest.
"""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from callback_transport import post
from webhooks import identifier
import social_production

EVENT = "social.messaging.inbound.received"
log = logging.getLogger("uvicorn.error")


class CallbackNotApproved(ValueError):
    pass


def cipher():
    return Fernet(os.environ["SOCIAL_MCP_SUBSCRIPTION_KEY"].encode("ascii"))


def configured(settings):
    if not settings or os.getenv("SOCIAL_MCP_ENABLED") != "true" or os.getenv("SOCIAL_MCP_EVENTS_ENABLED") != "true":
        return False
    try:
        cipher()
        return True
    except (KeyError, ValueError, TypeError):
        return False


def delivery_enabled(settings):
    return configured(settings) and os.getenv("SOCIAL_MCP_DELIVERY_ENABLED") == "true" and bool(os.getenv("SOCIAL_MCP_CALLBACK_HOST"))


def definition():
    props = {"provider": {"type": "string", "enum": ["instagram", "facebook"]},
             "conversation_id": {"type": "string"}}
    fields = {**props, "account_id": {"type": "string"}, "message_id": {"type": "string"}}
    return {"name": EVENT, "description": "New authenticated inbound message metadata. Use an approved pilot conversation ID or new-business-enquiries for the configured Instagram account. Business scope includes only verified new business inquiries; no historical replay.",
            "delivery": ["webhook"],
            "inputSchema": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False},
            "payloadSchema": {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}}


def scope(settings, args, subscription=False):
    if not settings or not isinstance(args, dict) or set(args) != {"provider", "conversation_id"}:
        raise ValueError("Invalid scope")
    provider, chat = identifier(args["provider"]), identifier(args["conversation_id"])
    matches = [key for key in settings[2] if key[0] == provider and key[2] == chat]
    if chat=="*" or "*" in chat:
        raise ValueError("Wildcard rejected")
    if len(matches)==1 and (chat!=social_production.MARKER or subscription):
        return matches[0]
    marker=social_production.marker(settings[2])
    if not subscription and marker and provider==marker[0]:
        key=(provider,marker[1],chat)
        if social_production.production_key(settings[2],key):
            return key
    raise ValueError("Outside authorised scope")


def schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS social_subscriptions (
        sid TEXT PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL, chat TEXT NOT NULL,
        url TEXT NOT NULL, encrypted BLOB NOT NULL, created REAL NOT NULL,
        expires REAL NOT NULL, active INTEGER NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS social_jobs (
        provider TEXT NOT NULL, account TEXT NOT NULL, chat TEXT NOT NULL, message_id TEXT NOT NULL,
        event_id TEXT NOT NULL, sid TEXT NOT NULL, stamp TEXT NOT NULL, state TEXT NOT NULL,
        attempts INTEGER NOT NULL, due REAL NOT NULL,
        PRIMARY KEY(provider,account,chat,message_id))""")


def signing_key(secret):
    if not isinstance(secret, str) or not secret.startswith("whsec_"):
        raise ValueError("Invalid callback secret")
    try:
        key = base64.b64decode(secret[6:], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid callback secret") from None
    if not 24 <= len(key) <= 64:
        raise ValueError("Invalid callback secret")
    return key


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def signed_body(sid, eid, payload, secret):
    body = canonical(payload)
    ts = str(int(time.time()))
    mac = hmac.new(signing_key(secret), eid.encode() + b"." + ts.encode() + b"." + body, hashlib.sha256).digest()
    return body, {"Content-Type": "application/json", "webhook-id": eid,
                  "webhook-timestamp": ts, "webhook-signature": "v1," + base64.b64encode(mac).decode(),
                  "X-MCP-Subscription-Id": sid}


def change_subscription(params, principal, settings, cancel=False):
    if not configured(settings) or not isinstance(params, dict) or params.get("name") != EVENT:
        raise ValueError("Invalid event")
    key = scope(settings, params.get("arguments"), subscription=True)
    d = params.get("delivery")
    if not isinstance(d, dict) or d.get("mode") != "webhook":
        raise ValueError("Invalid delivery")
    url = d.get("url")
    if not isinstance(url, str) or not 0 < len(url) <= 2048:
        raise ValueError("Invalid callback")
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.fragment or u.port not in (None,443):
        raise ValueError("Invalid callback")
    if not cancel:
        signing_key(d.get("secret"))
        ttl = params.get("ttlMs")
        if params.get("cursor") is not None or (ttl is not None and (type(ttl) is not int or ttl <= 0)):
            raise ValueError("Replay or TTL invalid")
    host = os.getenv("SOCIAL_MCP_CALLBACK_HOST")
    if u.hostname != host:
        if not host and re.fullmatch(r"[a-z0-9.-]{1,253}", u.hostname):
            log.warning("social_pilot unapproved callback hostname=%s", u.hostname)
        raise CallbackNotApproved()
    sid = "sub_" + hashlib.sha256(canonical([principal,url,EVENT,key])).hexdigest()
    now = time.time()
    with closing(sqlite3.connect(settings[1], timeout=10)) as conn:
        schema(conn)
        if cancel:
            with conn:
                conn.execute("UPDATE social_subscriptions SET active=0 WHERE sid=?", (sid,))
                conn.execute("UPDATE social_jobs SET state='cancelled' WHERE sid=? AND state='pending'", (sid,))
            return {}
        # Verify ownership before persisting the callback or its secret.
        challenge = secrets.token_urlsafe(32)
        body, headers = signed_body(sid, "msg_verification_" + secrets.token_hex(16),
                                    {"type":"verification","challenge":challenge}, d["secret"])
        status, raw = post(url, body, headers, host)
        reply = json.loads(raw) if 200 <= status < 300 else {}
        echo = reply.get("challenge") if isinstance(reply, dict) else None
        if not isinstance(echo,str) or not hmac.compare_digest(echo.encode(),challenge.encode()):
            raise ValueError("Challenge failed")
        now = time.time()
        expires = now + min(params.get("ttlMs") or 86400000, 86400000)/1000
        encrypted = cipher().encrypt(d["secret"].encode("ascii"))
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("""SELECT 1 FROM social_subscriptions WHERE provider=? AND account=? AND chat=?
                AND active=1 AND expires>? AND sid<>?""", key+(now,sid)).fetchone():
                raise ValueError("Overlapping subscription")
            old = conn.execute("SELECT active,expires FROM social_subscriptions WHERE sid=?", (sid,)).fetchone()
            if old and (not old[0] or old[1] <= now):
                conn.execute("UPDATE social_jobs SET state='cancelled' WHERE sid=? AND state='pending'", (sid,))
            conn.execute("""INSERT INTO social_subscriptions VALUES (?,?,?,?,?,?,?,?,1)
                ON CONFLICT(sid) DO UPDATE SET encrypted=excluded.encrypted,expires=excluded.expires,
                created=CASE WHEN active=1 AND expires>? THEN created ELSE excluded.created END,active=1""",
                (sid,)+key+(url,encrypted,now,expires,now))
            # Expired jobs are never reactivated during a subscription refresh.
            conn.execute("UPDATE social_jobs SET state='cancelled' WHERE sid=? AND state='pending' AND due<?", (sid,now-900))
    log.info("social_pilot native subscription verified")
    return {"id":sid,"refreshBefore":datetime.fromtimestamp(expires,timezone.utc).isoformat(),"cursor":None,"truncated":False}


def enqueue(conn, event, stamp, settings):
    # Called inside the same transaction as a newly recorded, unsuppressed event.
    if not delivery_enabled(settings) or event.direction != "inbound":
        return
    key = (event.provider,event.account,event.conversation)
    production=social_production.production_key(settings[2],key)
    if key not in settings[2] and not production:
        return
    subscription_key=(key[0],key[1],social_production.MARKER) if production else key
    now = time.time()
    occurred = event.occurred_at.timestamp()
    if not now-900 <= occurred <= now+60:
        return
    schema(conn)
    sub = conn.execute("""SELECT sid FROM social_subscriptions WHERE provider=? AND account=? AND chat=?
        AND active=1 AND expires>? AND created<=? ORDER BY created DESC LIMIT 1""",subscription_key+(now,occurred)).fetchone()
    if sub:
        conn.execute("""INSERT OR IGNORE INTO social_jobs VALUES (?,?,?,?,?,?,?,'pending',0,?)""",
                     key+(event.message_id,event.event_id,sub[0],stamp,now))


def tick(settings):
    if not delivery_enabled(settings):
        return
    now = time.time()
    with closing(sqlite3.connect(settings[1],timeout=10)) as conn:
        schema(conn)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            return
        # Never replay a callback whose previous delivery was uncertain after a crash.
        with conn:
            conn.execute("UPDATE social_jobs SET state='uncertain' WHERE state='claimed' AND due<?",(now,))
            conn.execute("""UPDATE social_jobs SET state='cancelled' WHERE state='pending'
                AND (NOT EXISTS (SELECT 1 FROM social_subscriptions s WHERE s.sid=social_jobs.sid AND s.active=1 AND s.expires>?)
                OR NOT EXISTS (SELECT 1 FROM events e WHERE e.provider=social_jobs.provider AND e.account=social_jobs.account
                    AND e.chat=social_jobs.chat AND e.message_id=social_jobs.message_id AND e.state='pending_context'))""",(now,))
            row=conn.execute("""SELECT j.provider,j.account,j.chat,j.message_id,j.event_id,j.sid,j.stamp,j.attempts,s.url,s.encrypted
                FROM social_jobs j JOIN social_subscriptions s ON s.sid=j.sid
                WHERE j.state='pending' AND j.due<=? AND s.active=1 AND s.expires>? ORDER BY j.due LIMIT 1""",(now,now)).fetchone()
            if not row:
                return
            key=row[:3]
            if (key not in settings[2] and not social_production.production_key(settings[2],key)) or datetime.fromisoformat(row[6]).timestamp()<now-900:
                conn.execute("UPDATE social_jobs SET state='cancelled' WHERE provider=? AND account=? AND chat=? AND message_id=?",row[:4])
                return
            conn.execute("""UPDATE social_jobs SET state='claimed',attempts=attempts+1,due=?
                WHERE provider=? AND account=? AND chat=? AND message_id=?""",(now+90,)+row[:4])
        provider,account,chat,mid,eid,sid,stamp,attempts,url,encrypted=row
        state="failed"
        preflight=None
        try:
            # Recheck the durable inbound state immediately before calling ChatGPT.
            fresh=conn.execute("""SELECT 1 FROM events e JOIN social_subscriptions s ON s.sid=?
                WHERE e.provider=? AND e.account=? AND e.chat=? AND e.message_id=?
                AND e.state='pending_context' AND s.active=1 AND s.expires>?""",(sid,)+row[:4]+(time.time(),)).fetchone()
            preflight=None
            if fresh and social_production.production_key(settings[2],row[:3]):
                try:
                    preflight=social_production.prepare_event(settings,row[:3],mid,stamp,attempts)
                except Exception:
                    social_production.diagnostic(settings,row[:3],mid,"failed","preflight_internal_error")
                    preflight="failed"
                # Report a technical failure to the same subscribed agent,
                # using metadata only; its tool checks forbid a response.
                if preflight=="retry":
                    state="pending"
                    fresh=False
                elif preflight=="skipped":
                    fresh=False
                elif preflight not in ("ready","failed"):
                    fresh=False
            # Recheck durable event/subscription after provider preflight.
            if fresh:
                fresh=conn.execute("""SELECT 1 FROM events e JOIN social_subscriptions s ON s.sid=?
                    WHERE e.provider=? AND e.account=? AND e.chat=? AND e.message_id=?
                    AND e.state='pending_context' AND s.active=1 AND s.expires>?""",
                    (sid,)+row[:4]+(time.time(),)).fetchone()
            if fresh:
                payload={"eventId":eid,"name":EVENT,"timestamp":stamp,
                         "data":{"provider":provider,"account_id":account,"conversation_id":chat,"message_id":mid},"cursor":None}
                body,headers=signed_body(sid,eid,payload,cipher().decrypt(encrypted).decode("ascii"))
                status,_=post(url,body,headers,os.environ["SOCIAL_MCP_CALLBACK_HOST"])
                if 200<=status<300:
                    state="delivered"
                elif (status in (408,429) or 500<=status<600) and attempts<2:
                    state="pending"
            else:
                state="pending" if preflight=="retry" else "cancelled"
        except (OSError,TimeoutError):
            # Do not blindly repeat a callback if delivery might already have occurred.
            state="uncertain"
        except Exception:
            state="failed"
        with conn:
            conn.execute("""UPDATE social_jobs SET state=?,due=? WHERE provider=? AND account=? AND chat=? AND message_id=?
                AND state='claimed'""",(state,time.time()+(min(8,2+attempts) if state=="pending" and preflight=="retry" else min(60,10*(2**min(attempts,3)))))+row[:4])
        log.info("social_pilot native event outcome=%s",state)


def health(settings):
    if not settings or not settings[1].exists():
        return {"active_subscriptions":0,"delivered_events":0}
    with closing(sqlite3.connect(settings[1],timeout=2)) as conn:
        try:
            # Counts only; no identifiers or callback URLs.
            return {"active_subscriptions":conn.execute("SELECT count(*) FROM social_subscriptions WHERE active=1 AND expires>?",(time.time(),)).fetchone()[0],
                    "delivered_events":conn.execute("SELECT count(*) FROM social_jobs WHERE state='delivered'").fetchone()[0]}
        except sqlite3.Error:
            return {"active_subscriptions":0,"delivered_events":0}


def verify_event(settings,args):
    key=scope(settings,{"provider":args["provider"],"conversation_id":args["conversation_id"]})
    mid=identifier(args["message_id"])
    if not settings[1].exists():
        raise ValueError("No event database")
    with closing(sqlite3.connect(settings[1],timeout=2)) as conn:
        row=conn.execute("""SELECT event_id,stamp,state FROM events WHERE provider=? AND account=? AND chat=? AND message_id=?
            AND direction='inbound'""",key+(mid,)).fetchone()
    if not row:
        raise ValueError("Unknown event")
    diag=social_production.get_diagnostic(settings,key,mid) if social_production.production_key(settings[2],key) else None
    return {"verified":True,"provider":key[0],"account_id":key[1],"conversation_id":key[2],"message_id":mid,
            "event_id":row[0],"timestamp":row[1],"state":row[2],"draft_eligible":row[2]=="pending_context" and 0 <= time.time()-datetime.fromisoformat(row[1]).timestamp() <= 900
                and not (diag and diag["state"] in ("failed","skipped")),
            **({"production_diagnostic":diag} if diag else {}),
            "send_authorized":False}
