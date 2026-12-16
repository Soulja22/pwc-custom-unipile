"""Persistent delivery queue. No worker is started by importing this module."""
from database import connection
from mcp_events import account_events_enabled

def enqueue_new_messages():
    # Only events received after the current subscription registration are eligible.
    # Older or answered messages are not replayed.
    with connection() as conn:
        # Preserve message deduplication when migrating between subscription scopes.
        return conn.execute("""INSERT INTO pwc_mcp_deliveries
          (subscription_id,account_id,message_id,event_id)
          SELECT DISTINCT ON (s.subscription_id,e.account_id,e.message_id)
            s.subscription_id,e.account_id,e.message_id,e.event_id
          FROM pwc_mcp_subscriptions s JOIN pwc_webhook_events e
            ON e.account_id=s.account_id AND (e.conversation_id=s.conversation_id
              OR (%s AND s.conversation_id='*' AND left(e.conversation_id,10)='CLASSIC_2-'))
          JOIN pwc_conversation_state c ON c.account_id=e.account_id
            AND c.conversation_id=e.conversation_id
          WHERE s.active AND s.expires_at>now() AND e.received_at>=s.created_at
            AND e.direction='inbound' AND e.message_id IS NOT NULL
            AND (s.conversation_id<>'*' OR (e.occurred_at>=s.created_at AND NOT EXISTS (
              SELECT 1 FROM pwc_mcp_subscriptions t WHERE t.account_id=s.account_id
                AND t.conversation_id=e.conversation_id AND t.active AND t.expires_at>now()
            )))
            AND NOT EXISTS (SELECT 1 FROM pwc_mcp_deliveries prior
              WHERE prior.account_id=e.account_id AND prior.message_id=e.message_id
              AND prior.subscription_id<>s.subscription_id AND prior.status IN ('delivered','leased','pending'))
            AND (c.last_outbound_at IS NULL OR c.last_outbound_at<e.occurred_at)
          ORDER BY s.subscription_id,e.account_id,e.message_id,e.received_at,e.event_id
          ON CONFLICT (subscription_id,account_id,message_id) DO NOTHING""",(account_events_enabled(),)).rowcount

def cancel_stale():
    with connection() as conn:
        return conn.execute("""UPDATE pwc_mcp_deliveries d
          SET status='cancelled',lease_until=NULL
          FROM pwc_mcp_subscriptions s,pwc_webhook_events e,pwc_conversation_state c
          WHERE d.subscription_id=s.subscription_id AND d.account_id=e.account_id
            AND d.event_id=e.event_id AND c.account_id=e.account_id
            AND c.conversation_id=e.conversation_id AND d.status IN ('pending','leased')
            AND (NOT s.active OR s.expires_at<=now() OR c.last_outbound_at>=e.occurred_at)
          """).rowcount

def claim():
    with connection() as conn:
        conn.execute("""UPDATE pwc_mcp_deliveries SET status='failed',lease_until=NULL
          WHERE attempts>=5 AND (status='pending' OR (status='leased' AND lease_until<=now()))""")
        return conn.execute("""WITH candidate AS (
          SELECT d.subscription_id,d.account_id,d.message_id
          FROM pwc_mcp_deliveries d JOIN pwc_mcp_subscriptions s USING(subscription_id)
          WHERE s.active AND s.expires_at>now() AND d.attempts<5
          AND ((d.status='pending' AND d.next_attempt_at<=now())
            OR (d.status='leased' AND d.lease_until<=now()))
          ORDER BY d.next_attempt_at FOR UPDATE OF d SKIP LOCKED LIMIT 1
          ) UPDATE pwc_mcp_deliveries d SET status='leased',attempts=d.attempts+1,
            lease_until=now()+interval '90 seconds'
          FROM candidate c WHERE d.subscription_id=c.subscription_id
            AND d.account_id=c.account_id AND d.message_id=c.message_id
          RETURNING d.subscription_id,d.account_id,d.message_id,d.attempts""").fetchone()

def finish(job, success, retryable=False):
    sid,account,message,attempt = job
    status = "delivered" if success else "pending" if retryable and attempt<5 else "failed"
    delay = min(300, 2**attempt * 5)
    with connection() as conn:
        return conn.execute("""UPDATE pwc_mcp_deliveries SET status=%s,lease_until=NULL,
            next_attempt_at=now()+make_interval(secs=>%s),
            delivered_at=CASE WHEN %s THEN now() ELSE NULL END
            WHERE subscription_id=%s AND account_id=%s AND message_id=%s
            AND status='leased' AND attempts=%s""",
            (status,delay,success,sid,account,message,attempt)).rowcount
