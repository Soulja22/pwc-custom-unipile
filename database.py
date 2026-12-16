"""PostgreSQL foundation. No provider data ingestion or outbound messaging."""
import os
from contextlib import contextmanager
import psycopg

@contextmanager
def connection():
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Database not configured")
    with psycopg.connect(url, connect_timeout=3, options="-c statement_timeout=3000 -c lock_timeout=2000") as conn:
        yield conn

def migrate():
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7620261215)")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_schema_migrations (
            version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
        )""")
        if conn.execute("SELECT 1 FROM pwc_schema_migrations WHERE version = 1").fetchone():
            return
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_webhook_events (
            account_id text NOT NULL, event_id text NOT NULL,
            event_type text NOT NULL, occurred_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now(),
            conversation_id text, message_id text,
            direction text CHECK (direction IN ('inbound','outbound','unknown')),
            processing_state text NOT NULL DEFAULT 'pending'
                CHECK (processing_state IN ('pending','processed','ignored','failed')),
            PRIMARY KEY (account_id, event_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_conversation_state (
            account_id text NOT NULL, conversation_id text NOT NULL,
            last_inbound_at timestamptz, last_outbound_at timestamptz,
            paused boolean NOT NULL DEFAULT true,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_id, conversation_id)
        )""")
        conn.execute("INSERT INTO pwc_schema_migrations(version) VALUES (1)")

def database_ready():
    try:
        with connection() as conn:
            return bool(conn.execute("SELECT 1 FROM pwc_schema_migrations WHERE version = 1").fetchone())
    except (psycopg.Error, RuntimeError, ValueError):
        return False


def store_event(event, *, opt_out=False):
    """Persist one scoped event and conservative conversation state atomically."""
    account, event_id, event_type, occurred, chat, message_id, direction = event
    with connection() as conn:
        row = conn.execute("""
            INSERT INTO pwc_webhook_events
                (account_id,event_id,event_type,occurred_at,conversation_id,message_id,direction)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (account_id,event_id) DO NOTHING RETURNING event_id
        """, event).fetchone()
        if row is None:
            return "duplicate"
        if opt_out and direction == "inbound":
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account+":"+chat,))
            conn.execute("""INSERT INTO pwc_conversation_policy(account_id,conversation_id,opted_out)
                VALUES (%s,%s,true) ON CONFLICT(account_id,conversation_id) DO UPDATE
                SET opted_out=true,updated_at=now()""",(account,chat))
        # Serialize per conversation and keep the latest observed timestamps.
        # Unknown direction is treated as outbound for conservative suppression.
        inbound = occurred if direction == "inbound" else None
        outbound = occurred if direction != "inbound" else None
        conn.execute("""
            INSERT INTO pwc_conversation_state
                (account_id,conversation_id,last_inbound_at,last_outbound_at,paused)
            VALUES (%s,%s,%s,%s,true)
            ON CONFLICT (account_id,conversation_id) DO UPDATE SET
                last_inbound_at=GREATEST(pwc_conversation_state.last_inbound_at,EXCLUDED.last_inbound_at),
                last_outbound_at=GREATEST(pwc_conversation_state.last_outbound_at,EXCLUDED.last_outbound_at),
                paused=true, updated_at=now()
        """, (account, chat, inbound, outbound))
        return "recorded"


def migrate_subscriptions():
    """Create version 2 without altering existing event ingestion."""
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7620261215)")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_mcp_subscriptions (
            subscription_id text PRIMARY KEY,
            account_id text NOT NULL,
            conversation_id text NOT NULL,
            callback_url text NOT NULL,
            encrypted_secret bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            active boolean NOT NULL DEFAULT false
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS pwc_mcp_deliveries (
            subscription_id text NOT NULL REFERENCES pwc_mcp_subscriptions(subscription_id) ON DELETE CASCADE,
            account_id text NOT NULL,
            message_id text NOT NULL,
            event_id text NOT NULL,
            status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','leased','delivered','failed','cancelled')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            lease_until timestamptz,
            delivered_at timestamptz,
            PRIMARY KEY (subscription_id,account_id,message_id),
            FOREIGN KEY (account_id,event_id) REFERENCES pwc_webhook_events(account_id,event_id)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS pwc_delivery_due ON pwc_mcp_deliveries(status,next_attempt_at)")
        conn.execute("INSERT INTO pwc_schema_migrations(version) VALUES (2) ON CONFLICT DO NOTHING")

def subscription_schema_ready():
    try:
        with connection() as conn:
            return bool(conn.execute("SELECT 1 FROM pwc_schema_migrations WHERE version=2").fetchone())
    except (psycopg.Error, RuntimeError, ValueError):
        return False
