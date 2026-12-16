"""Persistent reply reservations. No provider writes or automatic retries."""
import hashlib
from database import connection
from conversation_policy import blocked_in_transaction

def migrate_replies():
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7620261215)")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_reply_attempts (
          account_id text NOT NULL, conversation_id text NOT NULL,
          inbound_message_id text NOT NULL, reply_sha256 text NOT NULL,
          status text NOT NULL CHECK (status IN ('reserved','accepted','verified','rejected','uncertain')),
          provider_message_id text, created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY(account_id,inbound_message_id)
        )""")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS pwc_reply_provider_unique
          ON pwc_reply_attempts(account_id,provider_message_id)
          WHERE provider_message_id IS NOT NULL""")
        conn.execute("INSERT INTO pwc_schema_migrations(version) VALUES (3) ON CONFLICT DO NOTHING")

def reserve(account,chat,message,text):
    """One reservation per inbound message; uncertain attempts never auto-retry."""
    digest=hashlib.sha256(text.encode("utf-8")).hexdigest()
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
        if blocked_in_transaction(conn,account,chat):
            return False
        event=conn.execute("""SELECT occurred_at FROM pwc_webhook_events
          WHERE account_id=%s AND conversation_id=%s AND message_id=%s
          AND direction='inbound' ORDER BY occurred_at DESC LIMIT 1""",(account,chat,message)).fetchone()
        if not event:
            return False
        state=conn.execute("""SELECT last_inbound_at,last_outbound_at FROM pwc_conversation_state
          WHERE account_id=%s AND conversation_id=%s FOR UPDATE""",(account,chat)).fetchone()
        if not state or state[0] is None or state[0]>event[0] or (state[1] is not None and state[1]>=event[0]):
            return False
        if conn.execute("""SELECT 1 FROM pwc_reply_attempts WHERE account_id=%s
          AND conversation_id=%s AND status IN ('reserved','accepted','uncertain') LIMIT 1""",(account,chat)).fetchone():
            return False
        return conn.execute("""INSERT INTO pwc_reply_attempts
          (account_id,conversation_id,inbound_message_id,reply_sha256,status)
          VALUES (%s,%s,%s,%s,'reserved') ON CONFLICT DO NOTHING
          RETURNING inbound_message_id""",(account,chat,message,digest)).fetchone() is not None

def transition(account,chat,message,expected,status,provider_id=None):
    allowed={('reserved','accepted'),('reserved','rejected'),('reserved','uncertain'),
             ('accepted','verified'),('accepted','uncertain')}
    if (expected,status) not in allowed:
        raise ValueError("Invalid reply transition")
    if status in ('accepted','verified') and not provider_id:
        raise ValueError("Missing provider message ID")
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
        row=conn.execute("""UPDATE pwc_reply_attempts SET status=%s,
          provider_message_id=COALESCE(%s,provider_message_id),updated_at=now()
          WHERE account_id=%s AND conversation_id=%s AND inbound_message_id=%s
          AND status=%s RETURNING inbound_message_id""",
          (status,provider_id,account,chat,message,expected)).fetchone()
        if row and status=="verified":
            # Only provider-readback-verified bridge messages are registered here.
            conn.execute("""INSERT INTO pwc_outbound_attribution
              (account_id,conversation_id,message_id,origin,evidence)
              VALUES (%s,%s,%s,'automated','verified_bridge_send')
              ON CONFLICT(account_id,conversation_id,message_id) DO NOTHING""",
              (account,chat,provider_id))
        return row is not None

def status_for(account,chat,message):
    with connection() as conn:
        row=conn.execute("""SELECT status,provider_message_id,updated_at FROM pwc_reply_attempts
          WHERE account_id=%s AND conversation_id=%s AND inbound_message_id=%s""",
          (account,chat,message)).fetchone()
    return {"status":row[0],"provider_message_id":row[1],"updated_at":row[2].isoformat()} if row else {"status":"not_reserved"}


def authorize_submission(account,chat,message):
    """Serialize final authorization with policy changes, without a network call in the transaction.
    An authorized in-flight request cannot be recalled by a subsequent pause.
    """
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
        if blocked_in_transaction(conn,account,chat):
            return False
        row=conn.execute("""SELECT 1 FROM pwc_reply_attempts r
          JOIN pwc_webhook_events e ON e.account_id=r.account_id
            AND e.conversation_id=r.conversation_id AND e.message_id=r.inbound_message_id
          JOIN pwc_conversation_state c ON c.account_id=r.account_id AND c.conversation_id=r.conversation_id
          WHERE r.account_id=%s AND r.conversation_id=%s AND r.inbound_message_id=%s
            AND r.status='reserved' AND e.direction='inbound'
            AND c.last_inbound_at=e.occurred_at
            AND (c.last_outbound_at IS NULL OR c.last_outbound_at<e.occurred_at)
          LIMIT 1""",(account,chat,message)).fetchone()
        if not row:
            return False
        return conn.execute("""UPDATE pwc_reply_attempts SET updated_at=now()
          WHERE account_id=%s AND conversation_id=%s AND inbound_message_id=%s AND status='reserved'
          RETURNING inbound_message_id""",(account,chat,message)).fetchone() is not None
