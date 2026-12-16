"""Durable conversation policy, separate from webhook observation state."""
from database import connection

def migrate_policy():
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7620261215)")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_conversation_policy (
            account_id text NOT NULL, conversation_id text NOT NULL,
            paused boolean NOT NULL DEFAULT false,
            opted_out boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(account_id,conversation_id)
        )""")
        conn.execute("INSERT INTO pwc_schema_migrations(version) VALUES (4) ON CONFLICT DO NOTHING")
        conn.execute("CREATE INDEX IF NOT EXISTS pwc_outbound_takeover_idx ON pwc_webhook_events(account_id,conversation_id,occurred_at DESC) WHERE direction IN ('outbound','unknown')")
        conn.execute("INSERT INTO pwc_schema_migrations(version) VALUES (5) ON CONFLICT DO NOTHING")


def takeover_enabled():
    import os
    return os.getenv("MCP_AUTOMATIC_TAKEOVER_ENABLED", "").lower() == "true"

def blocked_in_transaction(conn,account,chat):
    row=conn.execute("""SELECT paused,opted_out FROM pwc_conversation_policy
        WHERE account_id=%s AND conversation_id=%s""",(account,chat)).fetchone()
    if row and row[1]:
        return "persistent_opt_out"
    if row and row[0]:
        return "operator_paused"
    if takeover_enabled():
        # Unattributed outbound activity is not proof of human origin.
        # Fail closed until attribution or expiry; known MCP reply IDs are exempt.
        row=conn.execute("""SELECT 1 FROM pwc_webhook_events e
            WHERE e.account_id=%s AND e.conversation_id=%s
              AND e.direction IN ('outbound','unknown')
              AND e.occurred_at > now()-interval '24 hours'
              AND NOT EXISTS (SELECT 1 FROM pwc_reply_attempts r
                WHERE r.account_id=e.account_id AND r.conversation_id=e.conversation_id
                  AND r.provider_message_id=e.message_id AND r.status IN ('accepted','verified'))
            LIMIT 1""",(account,chat)).fetchone()
        if row:
            return "outbound_origin_unverified"
    return None

def block_reason(account,chat):
    with connection() as conn:
        return blocked_in_transaction(conn,account,chat)

def record_opt_out(account,chat):
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
        conn.execute("""INSERT INTO pwc_conversation_policy(account_id,conversation_id,opted_out)
            VALUES (%s,%s,true) ON CONFLICT(account_id,conversation_id) DO UPDATE
            SET opted_out=true,updated_at=now()""",(account,chat))

def set_paused(account,chat,paused):
    if not isinstance(paused,bool):
        raise ValueError("Invalid pause state")
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
        conn.execute("""INSERT INTO pwc_conversation_policy(account_id,conversation_id,paused)
            VALUES (%s,%s,%s) ON CONFLICT(account_id,conversation_id) DO UPDATE
            SET paused=EXCLUDED.paused,updated_at=now()""",(account,chat,paused))
