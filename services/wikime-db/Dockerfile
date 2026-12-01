# syntax=docker/dockerfile:1

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

RUN groupadd --gid 1001 dbmigrate && \
    useradd --uid 1001 --gid 1001 --shell /usr/sbin/nologin --create-home dbmigrate

COPY --chown=dbmigrate:dbmigrate migrations/ ./migrations/
COPY --chown=dbmigrate:dbmigrate main.py ./main.py

USER dbmigrate

ENTRYPOINT ["python", "-u", "/app/main.py"]
CMD ["migrate"]
