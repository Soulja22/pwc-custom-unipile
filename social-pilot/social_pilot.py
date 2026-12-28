"""Offline, metadata-only Instagram/Facebook pilot gate. No I/O or sending.

The provider payload fields are provisional until verified with signed test
fixtures. Missing provider or direction is rejected, not inferred.
"""
from dataclasses import dataclass
from datetime import datetime
import json
from webhooks import MAX_BODY, identifier, timestamp, unique_keys, verify
import social_production

PROVIDERS = frozenset({"instagram", "facebook"})


@dataclass(frozen=True)
class SocialEvent:
    provider: str
    account: str
    conversation: str
    event_id: str
    message_id: str
    occurred_at: datetime
    direction: str
    business_candidate: bool = False


def normalize_social(raw, header, secret, allowed_chats, now=None):
    """Validate signature and exact (provider, account, conversation) scope.

    allowed_chats is a set of triples provisioned by an operator. No wildcard
    or future accounts are accepted. Return metadata only or None for ignored
    events; raise ValueError for malformed or unauthenticated input.
    """
    if not isinstance(raw, bytes) or len(raw) > MAX_BODY:
        raise ValueError("Invalid body")
    if not verify(raw, header, secret, now=now):
        raise ValueError("Invalid signature")
    event = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(event, dict):
        raise ValueError("Invalid event")
    provider = event.get("account_provider")
    if not isinstance(provider, str) or provider not in PROVIDERS:
        return None
    if event.get("type") != "message.new":
        return None
    account = identifier(event.get("account_id"))
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Invalid payload")
    chat = identifier(payload.get("chat_id"))
    key=(provider,account,chat)
    if "*" in account or "*" in chat or chat==social_production.MARKER or (key not in allowed_chats and not social_production.production_key(allowed_chats,key)):
        return None
    sender = payload.get("is_sender")
    if type(sender) is not bool:
        return None
    if payload.get("is_hidden") is True or payload.get("is_deleted") is True:
        return None
    return SocialEvent(provider, account, chat, identifier(event.get("id")),
                       identifier(payload.get("id")), timestamp(payload.get("timestamp")),
                       "outbound" if sender else "inbound", social_production.candidate(payload.get("text")))
