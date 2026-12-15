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
