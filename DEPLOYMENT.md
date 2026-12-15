# Railway staging bootstrap

Deploy branch staging/railway-bootstrap in an isolated Railway environment.
Use repository root, Dockerfile builder and /health health check.
Railway supplies PORT; no secrets are needed for this bootstrap.
Generate a public domain and verify GET /health returns status ok and sending_enabled false.
GET /ready reports bootstrap status, not operational webhook or MCP readiness.
POST /webhooks/unipile intentionally returns 503 until provider signature verification and durable storage are implemented. Do not register a real webhook yet.
No outbound messaging or live account access exists in this application.
Local tests: pip install -r requirements.txt; python -m unittest discover -s tests -v.
Do not merge or deploy to production before review.
