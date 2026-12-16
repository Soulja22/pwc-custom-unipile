"""Strict Unipile v2 webhook authentication and metadata-only normalization."""
import hashlib
import hmac
import json
import re
import time
from datetime import datetime

MAX_BODY = 1024 * 1024
MAX_AGE = 300

def verify(raw, header, secret, now=None):
    if not secret or not header or len(header) > 512:
        return False
    match = re.fullmatch(r"t=([0-9]{1,12}),\s*v0=([a-fA-F0-9]{64})", header)
    if not match:
        return False
    timestamp, signature = match.groups()
    if abs((time.time() if now is None else now) - int(timestamp)) > MAX_AGE:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.lower())

def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result

def identifier(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid identifier")
    return value

def timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Missing timezone")
    return dt

def normalize(raw, account, chat):
    event = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(event, dict):
        raise ValueError("Invalid event")
    if event.get("account_id") != account or event.get("type") != "message.new":
        return None
    if event.get("account_provider") not in (None, "linkedin"):
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Invalid payload")
    if chat is not None and payload.get("chat_id") != chat:
        return None
    chat = identifier(payload.get("chat_id"))
    sender = payload.get("is_sender")
    direction = "outbound" if sender is True else "inbound" if sender is False else "unknown"
    if payload.get("is_hidden") is True or payload.get("is_deleted") is True:
        direction = "unknown"
    return (identifier(account), identifier(event.get("id")), "message.new",
            timestamp(payload.get("timestamp")), identifier(chat),
            identifier(payload.get("id")), direction)
