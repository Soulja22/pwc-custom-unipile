"""Internal subscription repository. Not exposed to MCP until protocol review."""
import os
from datetime import datetime, timezone, timedelta
from cryptography.fernet import Fernet
from database import connection
from mcp_events import signing_key, subscription_id, validate_request

def cipher():
    key = os.environ.get("MCP_SUBSCRIPTION_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("Subscription encryption not configured")
    return Fernet(key.encode("ascii"))

def encrypt_secret(secret):
    signing_key(secret)
    return cipher().encrypt(secret.encode("ascii"))

def decrypt_secret(value):
    return cipher().decrypt(bytes(value)).decode("ascii")

def save_verified_subscription(params, principal, account, chat, host):
    """Internal only: caller must complete authenticated callback verification first."""
    delivery = validate_request(params, chat, host)
    if not principal or not account:
        raise ValueError("Missing authorised scope")
    sid = subscription_id(principal, delivery["url"], {"account_id":account,"conversation_id":chat})
    ttl = min(params.get("ttlMs") or 86400000, 86400000)
    expiry = datetime.now(timezone.utc) + timedelta(milliseconds=ttl)
    encrypted = encrypt_secret(delivery["secret"])
    with connection() as conn:
        # Serialize registration for this account; do not allow overlapping active callbacks.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(account,))
        conflict=conn.execute("""SELECT 1 FROM pwc_mcp_subscriptions
            WHERE account_id=%s AND subscription_id<>%s AND active AND expires_at>now()
              AND (conversation_id=%s OR conversation_id='*' OR %s='*') LIMIT 1
        """,(account,sid,chat,chat)).fetchone()
        if conflict:
            raise ValueError("overlapping_subscription")
        conn.execute("""INSERT INTO pwc_mcp_subscriptions
            (subscription_id,account_id,conversation_id,callback_url,encrypted_secret,expires_at,active)
            VALUES (%s,%s,%s,%s,%s,%s,true)
            ON CONFLICT (subscription_id) DO UPDATE SET
            encrypted_secret=EXCLUDED.encrypted_secret,expires_at=EXCLUDED.expires_at,
            active=true,created_at=CASE WHEN pwc_mcp_subscriptions.active AND pwc_mcp_subscriptions.expires_at>now() THEN pwc_mcp_subscriptions.created_at ELSE now() END
            WHERE pwc_mcp_subscriptions.account_id=EXCLUDED.account_id
            AND pwc_mcp_subscriptions.conversation_id=EXCLUDED.conversation_id
            AND pwc_mcp_subscriptions.callback_url=EXCLUDED.callback_url
        """, (sid,account,chat,delivery["url"],encrypted,expiry))
    return sid,expiry

def cancel_subscription(params,principal,account,chat,host):
    delivery = validate_request(params,chat,host,unsubscribe=True)
    if not principal or not account:
        raise ValueError("Missing authorised scope")
    sid = subscription_id(principal,delivery["url"],{"account_id":account,"conversation_id":chat})
    with connection() as conn:
        conn.execute("""UPDATE pwc_mcp_subscriptions SET active=false
            WHERE subscription_id=%s AND account_id=%s AND conversation_id=%s
        """,(sid,account,chat))
        conn.execute("""UPDATE pwc_mcp_deliveries SET status='cancelled',lease_until=NULL
            WHERE subscription_id=%s AND status IN ('pending','leased')
        """,(sid,))

def expire_subscriptions():
    with connection() as conn:
        conn.execute("UPDATE pwc_mcp_subscriptions SET active=false WHERE active AND expires_at<=now()")
        conn.execute("""UPDATE pwc_mcp_deliveries d SET status='cancelled',lease_until=NULL
            FROM pwc_mcp_subscriptions s WHERE s.subscription_id=d.subscription_id
            AND NOT s.active AND d.status IN ('pending','leased')""")
