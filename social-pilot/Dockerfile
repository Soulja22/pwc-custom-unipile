FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.12 uvicorn==0.34.2 httpx==0.28.1 'cryptography>=44.0.3,<47' 'PyJWT[crypto]>=2.10.1,<3' && useradd --create-home pilot && mkdir /data && chown pilot:pilot /data
COPY webhooks.py social_pilot.py social_receiver.py social_mcp.py social_events.py callback_transport.py social_messaging.py social_production.py ./
COPY tests/test_social_receiver.py ./test_social_receiver.py
COPY tests/test_social_native.py ./test_social_native.py
COPY tests/test_social_messaging.py ./test_social_messaging.py
COPY tests/test_social_production.py ./test_social_production.py
RUN python -m unittest -v test_social_receiver test_social_native test_social_messaging test_social_production
# The mounted volume hides image-time directory ownership. Initialise only
# the dedicated mount at runtime, then permanently drop root privileges.
USER root
EXPOSE 8000
CMD ["python", "-c", "import os,pwd; p=pwd.getpwnam('pilot'); os.chown('/data',p.pw_uid,p.pw_gid); os.chmod('/data',0o700); os.setgroups([p.pw_gid]); os.setgid(p.pw_gid); os.setuid(p.pw_uid); os.umask(0o077); os.execvp('uvicorn',['uvicorn','social_receiver:app','--no-access-log','--host','0.0.0.0','--port',os.getenv('PORT','8000')])"]
