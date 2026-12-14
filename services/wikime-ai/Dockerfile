# syntax=docker/dockerfile:1

FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache \
    WIKIME_TOKENIZER_VERSION="tiktoken-0.14.0:cl100k_base"

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY services/wikime-ai/requirements.txt ./requirements.txt
COPY services/wikime-db /tmp/wikime-db

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir /tmp/wikime-db && \
    rm -rf /tmp/wikime-db && \
    mkdir -p /opt/tiktoken-cache && \
    python -c "import hashlib, pathlib, tiktoken; enc = tiktoken.get_encoding('cl100k_base'); assert enc.name == 'cl100k_base'; asset = pathlib.Path('/opt/tiktoken-cache/9b5ad71b2ce5302211f9c61530b329a4922fc6a4'); assert asset.is_file(), f'Missing tiktoken cache asset: {asset}'; digest = hashlib.sha256(asset.read_bytes()).hexdigest(); assert digest == '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7', f'SHA-256 mismatch: {digest}'"

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache \
    WIKIME_TOKENIZER_VERSION="tiktoken-0.14.0:cl100k_base"

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1001 appuser && \
    useradd --uid 1001 --gid 1001 --shell /usr/sbin/nologin --create-home appuser

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder --chown=appuser:appuser /opt/tiktoken-cache /opt/tiktoken-cache
COPY --chown=appuser:appuser services/wikime-ai/app ./app

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; resp = urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3); sys.exit(0 if resp.status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
