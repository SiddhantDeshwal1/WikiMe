# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_012 - Document Updated Container Architecture, DB Persistence & Deployment Strategy
- **Started:** 2026-12-01 15:29:31
- **Finished:** 2026-12-01 15:31:44

## Checkpoints
- [x] Document 7-container topology & inter-service communication rules in `docs/PROGRESS.md` and `docs/diagrams/high_level_design.puml`
- [x] Align `services/wikime-db/docs/ARCHITECTURE.md` & `services/wikime-db/README.md` with shared library + one-shot migration pattern & polyglot source-of-truth rules
- [x] Document decoupled infra-vs-app Compose deployment (`docker-compose.infra.yml` vs `docker-compose.app.yml`), expand-and-contract migrations, crash/OOM hardening, off-VPS backups, and local dev seeding workflow
- [x] Update root `README.md` with updated container topology, communication flow, and DB isolation/deployment guide
- [x] Verify cross-references, update sprint/progress, commit via `git-commit` workflow, archive artifacts, and push to `origin main`
