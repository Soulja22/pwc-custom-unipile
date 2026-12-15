"""Offline, single-conversation replay. No network access or send capability."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

ACKNOWLEDGMENT = "Thanks for getting in touch. I’ll review your message and get back to you."
ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)")
KINDS = {"inbound", "manual_reply"}
FIELDS = {"conversation_id", "message_id", "kind", "occurred_at"}
MAX_EVENT_BYTES = 4096
SCHEMA_VERSION = 1


def checked_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Invalid identifier")
    return value


@dataclass(frozen=True)
class Event:
    conversation_id: str
    message_id: str
    kind: str
    occurred_at: str

    @classmethod
    def parse(cls, payload):
        if not isinstance(payload, dict) or payload.keys() != FIELDS:
            raise ValueError("Expected only conversation_id, message_id, kind, occurred_at")
        kind = payload["kind"]
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError("Unknown event kind")
        dt = payload["occurred_at"]
        if not isinstance(dt, str) or not TIME.fullmatch(dt):
            raise ValueError("Timestamp must be ISO 8601 with a timezone")
        normalized = datetime.fromisoformat(dt.replace("Z", "+00:00")).astimezone(UTC)
        return cls(checked_id(payload["conversation_id"]), checked_id(payload["message_id"]),
                   kind, normalized.isoformat(timespec="microseconds"))

    def fingerprint(self):
        fields = [self.conversation_id, self.message_id, self.kind, self.occurred_at]
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


class Replay:
    def __init__(self, db_path, conversation_id):
        self.path = db_path
        self.conversation_id = checked_id(conversation_id)

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def bind(self, db):
        """Must be called in the same write transaction as any mutation."""
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise ValueError("Unsupported database schema")
        if version == 0:
            db.execute("""CREATE TABLE replay_config (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                conversation_id TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE events (
                message_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK(kind IN ('inbound', 'manual_reply')),
                occurred_at TEXT NOT NULL,
                fingerprint TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX events_by_kind_time ON events(kind, occurred_at, message_id)")
            db.execute("INSERT INTO replay_config VALUES (1, ?)", (self.conversation_id,))
            db.execute("PRAGMA user_version = 1")
        binding = db.execute("SELECT conversation_id FROM replay_config WHERE singleton = 1").fetchone()
        if binding != (self.conversation_id,):
            raise ValueError("Database is bound to another conversation")

    def apply(self, payload):
        event = Event.parse(payload)
        if event.conversation_id != self.conversation_id:
            return {"result": "ignored_other_conversation"}
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.bind(db)
            existing = db.execute(
                "SELECT fingerprint FROM events WHERE message_id = ?", (event.message_id,)
            ).fetchone()
            if existing:
                if existing[0] != event.fingerprint():
                    raise ValueError("Conflicting event for an existing message ID")
                return {"result": "duplicate"}
            db.execute("INSERT INTO events VALUES (?, ?, ?, ?)",
                       (event.message_id, event.kind, event.occurred_at, event.fingerprint()))
            return {"result": "recorded"}

    def draft(self):
        # The current draft is a projection of durable event metadata, not a queue.
        # A reply at the same timestamp also suppresses a draft (fail closed).
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.bind(db)
            row = db.execute("""
                SELECT i.message_id FROM events i
                WHERE i.kind = 'inbound'
                  AND NOT EXISTS (SELECT 1 FROM events m
                    WHERE m.kind = 'manual_reply' AND m.occurred_at >= i.occurred_at)
                ORDER BY i.occurred_at DESC, i.message_id DESC LIMIT 1
            """).fetchone()
        if row is None:
            return None
        return {"conversation_id": self.conversation_id, "source_message_id": row[0],
                "status": "review_only", "text": ACKNOWLEDGMENT}


def read_payload(path):
    with Path(path).open("rb") as f:
        data = f.read(MAX_EVENT_BYTES + 1)
    if len(data) > MAX_EVENT_BYTES:
        raise ValueError("Event file is too large")
    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate keys are not allowed")
        return obj
    return json.loads(data, object_pairs_hook=unique_object)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Local database in a private directory")
    parser.add_argument("--conversation", required=True, help="Fictional conversation ID")
    sub = parser.add_subparsers(dest="command", required=True)
    apply = sub.add_parser("apply", help="Replay a normalized fictional metadata event")
    apply.add_argument("event_file")
    sub.add_parser("draft", help="Show the current internal draft or null")
    args = parser.parse_args(argv)
    try:
        replay = Replay(args.db, args.conversation)
        result = (replay.apply(read_payload(args.event_file))
                  if args.command == "apply" else replay.draft())
    except (OSError, OverflowError, sqlite3.Error, ValueError):
        # Do not log incoming payloads, filenames or database internals.
        print("Replay rejected: check the event format and database binding.", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
