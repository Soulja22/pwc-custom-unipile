FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home appuser
COPY app.py database.py webhooks.py mcp_discovery.py mcp_events.py callback_transport.py subscriptions.py delivery_queue.py event_worker.py conversation_context.py oauth_resource.py reply_ledger.py reply_eligibility.py reply_transport.py conversation_policy.py operator_console.py processing_audit.py ./
RUN python -c "import app; import processing_audit"
USER appuser
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
