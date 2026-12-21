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

def blocked_in_transaction(conn,account,chat):
    row=conn.execute("""SELECT paused,opted_out FROM pwc_conversation_policy
        WHERE account_id=%s AND conversation_id=%s""",(account,chat)).fetchone()
    if row and row[1]:
        return "persistent_opt_out"
    if row and row[0]:
        return "operator_paused"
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
