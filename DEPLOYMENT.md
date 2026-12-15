# Railway draft-only database foundation

Deploy branch staging/railway-bootstrap in an isolated Railway environment.
Use repository root, Dockerfile builder and /health health check.
Railway supplies PORT. Set DATABASE_URL using a private Railway Postgres reference.
The application runs an idempotent transactional schema migration at startup. If migration fails, check service logs and redeploy once configuration is fixed.
GET /health returns status ok and sending_enabled false.
GET /ready returns database_ready when the schema is accessible; otherwise HTTP 503.
POST /webhooks/unipile intentionally returns 503 until provider signature verification and durable ingestion are implemented. Do not register a real webhook yet.
No outbound messaging or live account access exists in this application.
Local tests: pip install -r requirements.txt; python -m unittest discover -s tests -v.
Do not merge or activate production ingestion before review.


## Scoped webhook ingestion

Keep the Unipile destination disabled while configuring. Rotate any exposed webhook signing secret in Unipile and store its replacement directly in Railway, never in GitHub or chat.

Set UNIPILE_ACCOUNT_ID to the authorised account, UNIPILE_TEST_CHAT_ID to a controlled consenting test conversation, and UNIPILE_WEBHOOK_SECRET to the rotated endpoint secret. WEBHOOK_ENABLED must remain false until these are configured and the deployment is reviewed.

The receiver verifies Unipile v2 t/v0 HMAC-SHA256 signatures over timestamp + "." + exact raw body with a 300-second freshness window. It stores only metadata for message.new events within the selected account and chat. Other accounts, chats, providers and event types are ignored. No message text, attachments, AI callbacks or sends are implemented.

After deployment and review, set WEBHOOK_ENABLED=true and confirm /ready reports webhook_enabled true. Enable only the matching Unipile destination. Send a controlled test message and inspect delivery logs and the scoped event record. Verify duplicate deliveries do not add another event row; manually reply and verify the last outbound timestamp. Disable the destination and WEBHOOK_ENABLED on failure. Do not broaden to other conversations yet.

The earlier bootstrap-only webhook description above is superseded by this section. Native MCP events and draft generation remain unimplemented.

## MCP discovery foundation

The /mcp POST endpoint is disabled by default. MCP_ENABLED=true and a securely generated MCP_ACCESS_TOKEN of at least 32 characters permit a controlled bearer-authenticated discovery test only. Keep disabled until reviewed; do not share the token. MCP_ALLOWED_ORIGIN optionally permits one browser origin. The readiness endpoint distinguishes discovery from full MCP event readiness. No subscription or callback support is advertised yet. ChatGPT plugin authentication compatibility remains to be tested; this is not an OAuth implementation. No outbound sending exists.
