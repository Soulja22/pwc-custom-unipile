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
from mcp_events import account_events_enabled
from conversation_context import fetch, project
from conversation_policy import record_opt_out
from reply_eligibility import OPT_OUT
from urllib.parse import quote
from urllib.error import HTTPError, URLError

def personal_chat(account, chat):
    if not chat.startswith('CLASSIC_2-'):
        return False
    item=fetch(quote(account,safe='')+'/chats/'+quote(chat,safe=''))
    return (isinstance(item,dict) and item.get('id')==chat and item.get('provider')=='linkedin'
            and item.get('type')=='1to1' and item.get('is_readonly') is False
            and isinstance(item.get('folders'),list) and 'INBOX' in item['folders']
            and not any(x in item['folders'] for x in ('SPAM','TRASH','JOBS')))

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
        return conn.execute("""SELECT s.callback_url,s.encrypted_secret,e.event_id,e.conversation_id,e.message_id,e.occurred_at,s.conversation_id
          FROM pwc_mcp_deliveries d JOIN pwc_mcp_subscriptions s USING(subscription_id)
          JOIN pwc_webhook_events e ON e.account_id=d.account_id AND e.event_id=d.event_id
          JOIN pwc_conversation_state c ON c.account_id=e.account_id AND c.conversation_id=e.conversation_id
          WHERE d.subscription_id=%s AND d.account_id=%s AND d.message_id=%s AND d.attempts=%s
            AND d.status='leased' AND d.lease_until>now() AND s.active AND s.expires_at>now()
            AND s.account_id=d.account_id AND (s.conversation_id=e.conversation_id OR (%s AND s.conversation_id='*'))
            AND e.direction='inbound' AND (c.last_outbound_at IS NULL OR c.last_outbound_at<e.occurred_at)
          """,(sid,account,message,attempt,account_events_enabled())).fetchone()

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
    url,encrypted,event_id,chat,message,occurred,scope=row
    if job[1]!=os.getenv("UNIPILE_ACCOUNT_ID") or (scope=="*" and not account_events_enabled()) or (scope!="*" and chat!=os.getenv("UNIPILE_TEST_CHAT_ID")):
        finish(job,False)
        return "out_of_scope"
    try:
        if scope=='*':
            if not personal_chat(job[1],chat):
                finish(job,False)
                return 'non_personal_chat'
            raw=fetch(quote(job[1],safe='')+'/chats/'+quote(chat,safe='')+'/messages/'+quote(message,safe=''))
            trigger=project(raw,chat)
            if not trigger or trigger['direction']!='inbound' or trigger['message_id']!=message:
                finish(job,False)
                return 'invalid_trigger'
            if OPT_OUT.search(trigger["text"]):
                record_opt_out(job[1],chat)
            if current_job(job) is None:
                finish(job,False)
                return 'stale'
        payload=event_payload(event_id,chat,message,occurred)
        body,headers=signed_body(job[0],event_id,payload,decrypt_secret(encrypted))
        status,_=post(url,body,headers,host)
    except HTTPError as exc:
        finish(job,False,exc.code in (408,429) or 500<=exc.code<600)
        return 'provider_http_error'
    except (OSError,TimeoutError,URLError):
        finish(job,False,True)
        return "retry"
    except Exception:
        finish(job,False)
        return "failed"
    success=200<=status<300
    retryable=status in (408,429) or 500<=status<600
    finish(job,success,retryable)
    return "delivered" if success else "retry_or_failed"
