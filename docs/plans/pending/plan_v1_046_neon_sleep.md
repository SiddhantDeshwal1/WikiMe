# Plan: `V1_046` — WikiMe: Let Neon Sleep Between Real Work

**Target:** Zero persistent WikiMe PostgreSQL sessions between real user requests or background jobs, so Neon computes suspend after their idle timeout (`https://neon.com/faster`). Cold-start latency is acceptable.

**Selected Options:**
- **Resend status tracking:** Signed Resend webhooks (`POST /api/v1/webhooks/resend` verifying Svix headers + raw body BEFORE acquiring any DB connection), stopping recurring `GET /emails` polling.
- **Recovery / missed-signal window:** One daily scan at **03:00 UTC** (plus startup scan + local timers for known retry/lease due times).

---

## Phase 1 (`V1_046.1`) — Measure Baseline & Lifecycle Pool / Healthz / Worker Control
- [x] **1.1 Baseline Neon Measurement (read-only):** Repository pool/worker/`/healthz` audit completed (`min_size=2` -> `0`, `/healthz` DB query -> `/readyz`, polling removed); live Neon MCP returned `Unauthorized: rejected by transport`, so operator records live CU-hour slope, `pg_stat_activity`, and Resend dashboard check on console.
- [x] **1.2 Release Idle PG Pools:** Default `wikime-backend` and `wikime-ai` `asyncpg` pools to `min_size=0`, `max_inactive_connection_lifetime=60` (preserving `max_size` and TLS `sslmode=verify-full`). Check/keep workers `min_size=0`, `max_inactive_connection_lifetime=60`.
- [x] **1.3 Separate `/healthz` vs `/readyz`:**
  - Make `/healthz` on `wikime-backend`, `wikime-ai`, and `wikime-web` (check) strictly database-free process liveness checks.
  - Add `/readyz` executing a bounded `SELECT 1` DB check on `wikime-backend` & `wikime-ai`, used strictly for deploy/rollout readiness gates (`deploy.sh` / `pull-deploy.sh` / `healthcheck.sh`).
- [x] **1.4 Conditional Knowledge Worker Runtime:** When `AI_ENABLED=false` / `KNOWLEDGE_RAG_ENABLED=false` (i.e. AI/RAG disabled), do NOT start or keep `wikime-knowledge-worker` running; reconciled `deploy.sh`, `pull-deploy.sh`, and `worker.py` `main_async`.

## Phase 2 (`V1_046.2`) — Local Disposable Redis Wake Signaling & Scheduled Daily Recovery
- [x] **2.1 Post-Commit Redis Wake Publisher:** Publish lightweight payload-free wake signals on Redis channels (`wikime:wake:outbox`, `wikime:wake:knowledge`) ONLY AFTER transaction commit for committed `email_outbox` or `knowledge_jobs` rows. Never put durable payloads in Redis; if Redis publish fails/is unreachable, log degraded warning and retain committed PG row (recovered by 03:00 UTC scan).
- [x] **2.2 Worker Wake + Local Timers + Single 03:00 UTC Recovery Scan:**
  - Replaced 5s/2s/360s recurring idle DB polls in `wikime-outbox-worker` and `wikime-knowledge-worker` with startup scan, Redis pub/sub wake listener (reconnect without PG queries), local timers for earliest `next_attempt_at`/`lease_expires_at`, and daily **03:00 UTC** recovery scan (`needs_reconciliation` after 24h without guessing or resending).

## Phase 3 (`V1_046.3`) — Signed Resend Webhooks & Needs-Reconciliation Schema (`0010`)
- [x] **3.1 Migration `0010_neon_sleep_webhook_inbox_and_email_reconcile.sql`:**
  - Forward-only DDL (and `schemas/schema.sql`) adding `email_webhook_inbox` and `email_outbox` reconciliation columns/indexes.
- [x] **3.2 `POST /api/v1/webhooks/resend` Endpoint (`wikime-backend`):**
  - Pre-DB Svix HMAC-SHA256 verification, replay/duplicate idempotency in `email_webhook_inbox`, `provider_event_at` ordering, event-before-`email_id` deferred match, `503` on DB outage.
- [x] **3.3 Stop `GET /emails` Status Polling & Safe Stuck-Email Closure:**
  - Stopped `GET /emails` polling in worker (`reconcile=False`); 24h `reconcile_stale_accepted_emails` implemented; operator inspects the 2 pre-existing Resend emails on dashboard and marks `delivered` only with evidence else `needs_reconciliation`.

## Phase 4 (`V1_046.4`) — Deployment Alignment, OCI Vault `RESEND_WEBHOOK_SECRET` & Verification
- [x] **4.1 Infra & Secret Readiness:** Reconciled Redis env injection for backend & workers (`deploy.sh` + `prod.env.j2`), `/readyz` probes (`healthcheck.sh`), conditional `knowledge-worker` (`deploy.sh` + `pull-deploy.sh`), and `RESEND_WEBHOOK_ENABLED=false` + `alpha-home-01-wikime-resend-webhook-secret` Vault activation runbook (`vault.md` + `infra/README.md`).
- [x] **4.2 Comprehensive Automated Tests (PG 18):** All DB (`164 passed`), Backend (`163 passed`), AI (`536 passed, 3 xfailed`), and Infra/Auth scripts verified clean.
- [x] **4.3 Docs, Verification & Local Commit:** Reconciled architecture/deployment/runbook docs and committed locally on `main` (NO push without explicit approval); post-deploy Resend subscription activation, Vault secret creation, and 24–48h Neon observation checklist documented.
