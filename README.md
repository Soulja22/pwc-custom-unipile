# PWC messaging bridge · draft-only replay

Phase 1 validates one fictional conversation offline: an inbound event produces an internal acknowledgment draft, replaying it does not create another, and a later or same-time manual reply suppresses that draft. This is a local replay harness, not a deployed MCP server or a Unipile integration.

## Run locally

Python 3.11+; no dependencies or credentials. Use only fictional events. Run from the repository root:

```sh
work=$(mktemp -d)
python3 replay.py --db "$work/replay.sqlite3" --conversation demo-chat apply fixtures/inbound.json
python3 replay.py --db "$work/replay.sqlite3" --conversation demo-chat draft
python3 replay.py --db "$work/replay.sqlite3" --conversation demo-chat apply fixtures/inbound.json
python3 replay.py --db "$work/replay.sqlite3" --conversation demo-chat apply fixtures/manual-reply.json
python3 replay.py --db "$work/replay.sqlite3" --conversation demo-chat draft
python3 -m unittest discover -s tests -v
```

Expected: `recorded`, a `review_only` draft, `duplicate`, `recorded`, then `null`. The acknowledgment is a static placeholder for testing the workflow, not an AI-generated response. Nothing is sent.

## Boundaries and next step

- The local contract requires a conversation ID, a stable message ID, an event kind and a timestamp with a timezone. It is not a provider schema. No message bodies, tokens or personal data belong in the database or this public repository.
- SQLite binds the file to one conversation and serialises duplicate checks. Conflicting IDs are rejected; a manual reply at or after an inbound event suppresses it even if deliveries arrive out of order. A genuinely newer inbound may create a draft again.
- There is no HTTP endpoint, provider client, hosted MCP registration, AI call, deployment configuration or outbound path. Do not use this prototype with real messages or as an operational inbox.
- Before an isolated live pilot: confirm the permitted provider/workspace event route and one-conversation filtering; validate the native event contract and verified manual-reply identity; add authenticated ingress, durable staging storage, scoped reviewer access and retention; then verify ingress-to-draft once without granting send permissions. Keep raw provider payloads and credentials outside this repository.
