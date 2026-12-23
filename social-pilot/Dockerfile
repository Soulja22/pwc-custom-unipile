FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.12 uvicorn==0.34.2 httpx==0.28.1 && useradd --create-home pilot && mkdir /data && chown pilot:pilot /data
COPY webhooks.py social_pilot.py social_receiver.py ./
COPY tests/test_social_receiver.py ./test_social_receiver.py
RUN python -m unittest -v test_social_receiver
USER pilot
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn social_receiver:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
