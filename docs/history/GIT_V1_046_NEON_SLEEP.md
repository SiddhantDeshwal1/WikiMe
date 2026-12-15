# GIT Summary: `[V1_046]` Let Neon Sleep Between Real Work

- **Task ID & Title:** `[V1_046]` WikiMe: Let Neon Sleep Between Real Work (`plan_v1_046_neon_sleep.md`)
- **Branch:** `main` (local commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Pools & Liveness Separation:** Updated `wikime_db.pool.create_pool`, `wikime-backend` (`init_db_pool`), and `wikime-ai` (`lifespan`) to `min_size=0`, `max_inactive_connection_lifetime=60.0` (preserving `max_size=10` and TLS `verify-full`). Separated DB-free `GET /healthz` from DB-backed `GET /readyz` (`200`/`503`) on backend & AI and updated `infra/scripts/healthcheck.sh`.
  - **Conditional Knowledge Worker & Local Disposable Redis Drift:** Updated `deploy.sh`, `pull-deploy.sh`, and `app.worker` (`main_async`) to skip `wikime-knowledge-worker` when `AI_ENABLED=false` & `KNOWLEDGE_RAG_ENABLED=false`, and reconciled `REDIS_ENABLED`/`REDIS_URL` into `backend`, `worker`, and enabled `knowledge_worker`.
  - **Event-Driven Wake & `03:00 UTC` Daily Recovery:** Added post-commit `publish_wake_signal` (`app/wake.py`, fail-open on Redis outage), removed 5s/2s/360s idle DB polling and `GET /emails` status polling in `OutboxWorkerRunner` & `KnowledgeWorkerRunner`, added local `next_attempt_at`/`lease_expires_at` timers + Redis pub/sub wake (reconnect backoff without PG queries) + single `03:00 UTC` daily scan (`needs_reconciliation` after 24h without guessing/resending).
  - **Signed Resend Webhooks (`0010`):** Added forward-only migration `0010_neon_sleep_webhook_inbox_and_email_reconcile.sql` (`email_webhook_inbox`, `email_outbox` ordering/audit columns) and `POST /api/v1/webhooks/resend` verifying Svix HMAC signatures before any DB pool acquisition, handling duplicate/out-of-order events, deferred `email_id` matching, and `503` on DB unavailability. Added `RESEND_WEBHOOK_ENABLED=false` default & Vault activation steps for `alpha-home-01-wikime-resend-webhook-secret`.
- **Verification:**
  - `wikime-db` (PG 18): `164 passed` (incl. `test_v2_neon_sleep_db.py`)
  - `wikime-backend` (PG 18): `163 passed` (incl. `test_neon_sleep_backend.py`)
  - `wikime-ai` (PG 18 + Qdrant): `536 passed, 3 xfailed` (incl. `test_neon_sleep_ai.py`)
  - `infra/` + `scripts/authentication/`: `validate-oci-secrets-map.py`, `10` + `21` unit tests, `ansible-playbook --syntax-check`, `test_deploy_oci_vault.sh` Scenarios 1–12, `test_pull_deploy.sh` Scenarios 1–8 clean
  - `ruff check` & `python -m compileall`: clean
- **Operational Post-Deploy Actions Remaining:**
  1. Deploy verified code, then create `alpha-home-01-wikime-resend-webhook-secret` from laptop via `oci-secret-add`, map `RESEND_WEBHOOK_SECRET`, enable `RESEND_WEBHOOK_ENABLED=true`, and subscribe Resend webhooks.
  2. Inspect the 2 pre-existing stuck emails in the Resend dashboard and reconcile/audit accordingly.
  3. Observe Neon for 24–48h after deploy (0 idle sessions 90s after work, compute auto-suspend, flat CU-hours).
