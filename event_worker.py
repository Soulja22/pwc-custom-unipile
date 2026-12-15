"""Internal callback verification and single delivery attempt. No automatic startup."""
import hmac
import json
import os
import secrets
from callback_transport import post
from mcp_events import signed_body, verification_payload, event_payload, validate_request, subscription_id
from subscriptions import save_verified_subscription, decrypt_secret
from database import connection
from delivery_queue import claim, finish, enqueue_new_messages, cancel_stale

def verify_and_register(params, principal, account, chat, host):
    delivery=validate_request(params,chat,host)
    sid=subscription_id(principal,delivery["url"],{"account_id":account,"conversation_id":chat})
    challenge=verification_payload()
    body,headers=signed_body(sid,"msg_verification_"+secrets.token_hex(16),challenge,delivery["secret"])
    status,raw=post(delivery["url"],body,headers,host)
    if not 200<=status<300:
        raise ValueError("challenge_failed")
    reply=json.loads(raw)
    echoed=reply.get("challenge") if isinstance(reply,dict) else None
    if not isinstance(echoed,str) or not hmac.compare_digest(echoed.encode(),challenge["challenge"].encode()):
        raise ValueError("challenge_failed")
    sid,expiry=save_verified_subscription(params,principal,account,chat,host)
    return {"id":sid,"refreshBefore":expiry.isoformat(),"cursor":None,"truncated":False}

def current_job(job):
    sid,account,message,attempt=job
    with connection() as conn:
        return conn.execute("""SELECT s.callback_url,s.encrypted_secret,e.event_id,e.conversation_id,e.message_id,e.occurred_at
          FROM pwc_mcp_deliveries d JOIN pwc_mcp_subscriptions s USING(subscription_id)
          JOIN pwc_webhook_events e ON e.account_id=d.account_id AND e.event_id=d.event_id
          JOIN pwc_conversation_state c ON c.account_id=e.account_id AND c.conversation_id=e.conversation_id
          WHERE d.subscription_id=%s AND d.account_id=%s AND d.message_id=%s AND d.attempts=%s
            AND d.status='leased' AND d.lease_until>now() AND s.active AND s.expires_at>now()
            AND s.account_id=d.account_id AND s.conversation_id=e.conversation_id
            AND e.direction='inbound' AND (c.last_outbound_at IS NULL OR c.last_outbound_at<e.occurred_at)
          """,(sid,account,message,attempt)).fetchone()

def tick():
    # Manual/test entry point only; activation requires separate integration review.
    if os.getenv("MCP_ENABLED","").lower()!="true" or os.getenv("MCP_DELIVERY_ENABLED","").lower()!="true":
        return "disabled"
    host=os.getenv("MCP_CALLBACK_HOST")
    if not host or not os.getenv("MCP_SUBSCRIPTION_ENCRYPTION_KEY"):
        return "not_configured"
    cancel_stale()
    enqueue_new_messages()
    job=claim()
    if job is None:
        return "idle"
    row=current_job(job)
    if row is None:
        finish(job,False)
        return "stale"
    url,encrypted,event_id,chat,message,occurred=row
    if job[1]!=os.getenv("UNIPILE_ACCOUNT_ID") or chat!=os.getenv("UNIPILE_TEST_CHAT_ID"):
        finish(job,False)
        return "out_of_scope"
    try:
        payload=event_payload(event_id,chat,message,occurred)
        body,headers=signed_body(job[0],event_id,payload,decrypt_secret(encrypted))
        status,_=post(url,body,headers,host)
    except (OSError,TimeoutError):
        finish(job,False,True)
        return "retry"
    except Exception:
        finish(job,False)
        return "failed"
    success=200<=status<300
    retryable=status in (408,429) or 500<=status<600
    finish(job,success,retryable)
    return "delivered" if success else "retry_or_failed"
