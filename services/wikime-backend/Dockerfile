# syntax=docker/dockerfile:1

FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY services/wikime-backend/requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY services/wikime-db /tmp/wikime-db
RUN pip install --no-cache-dir --no-deps --no-build-isolation /tmp/wikime-db && \
    rm -rf /tmp/wikime-db

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1001 appuser && \
    useradd --uid 1001 --gid 1001 --shell /usr/sbin/nologin --create-home appuser && \
    mkdir -p /var/lib/wikime/uploads && \
    chown -R appuser:appuser /var/lib/wikime

COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appuser services/wikime-backend/app/ ./app/

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; resp = urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); sys.exit(0 if resp.status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
