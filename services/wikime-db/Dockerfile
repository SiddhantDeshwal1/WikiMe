# syntax=docker/dockerfile:1

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY services/wikime-db/requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

RUN groupadd --gid 1001 dbmigrate && \
    useradd --uid 1001 --gid 1001 --shell /usr/sbin/nologin --create-home dbmigrate

COPY --chown=dbmigrate:dbmigrate services/wikime-db/pyproject.toml ./pyproject.toml
COPY --chown=dbmigrate:dbmigrate services/wikime-db/README.md ./README.md
COPY --chown=dbmigrate:dbmigrate services/wikime-db/wikime_db/ ./wikime_db/
COPY --chown=dbmigrate:dbmigrate services/wikime-db/migrations/ ./migrations/
COPY --chown=dbmigrate:dbmigrate services/wikime-db/main.py ./main.py

RUN pip install --no-deps --no-build-isolation --no-cache-dir .

USER dbmigrate

ENTRYPOINT ["python", "-u", "/app/main.py"]
CMD ["migrate"]
