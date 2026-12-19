# Plan: V1_012 - Document Updated Container Architecture, DB Persistence & Deployment Strategy

## Phase 1: Registration & Planning
- [x] Register `V1_012` in `docs/PROGRESS.md`
- [x] Load `V1_012` into root `SPRINT.md` with start timestamp
- [x] Create `plan_db_architecture_docs.md`

## Phase 2: Database Layer & Master Architecture Docs
- [x] Update `services/wikime-db/docs/ARCHITECTURE.md` with polyglot source-of-truth model, shared library + one-shot migration runner pattern, crash/OOM safety boundaries, and local dev seeding rules
- [x] Update `services/wikime-db/README.md` to clarify current daemon vs. target one-shot migration + shared package design
- [x] Update `docs/PROGRESS.md` Section 8 (monorepo topology, 7-container architecture, infra-vs-app Compose deployment split, CI/CD DB isolation, expand-and-contract migrations, off-VPS backups, and local testing without raw prod clones)
- [x] Update `docs/diagrams/high_level_design.puml` to reflect the 7-container topology (`wikime-web`, `wikime-backend`, `wikime-ai`, `wikime-db-migrate`, `postgres`, `redis`, `qdrant`) and shared `wikime-db` library boundary

## Phase 3: Root README & Verification
- [x] Update root `README.md` with the 7-container table, updated architecture diagram, communication rules, decoupled CI/CD deployment & DB safety summary, and local development workflow
- [x] Verify Markdown/Mermaid/PlantUML formatting, internal links, and consistency across `README.md`, `docs/PROGRESS.md`, `services/wikime-db/docs/ARCHITECTURE.md`, and `services/wikime-db/README.md`

## Phase 4: Git Commit, Archiving & Push
- [x] Check off all completed items in `plan_db_architecture_docs.md`, `SPRINT.md` (add `Finished:` timestamp), and `docs/PROGRESS.md` (`[x]`)
- [x] Create `GIT.md` summary, commit with `GENAI=YES docs(architecture): [V1_012] ...`, archive `GIT.md` and `plan_db_architecture_docs.md` to `docs/history/`, and push to `origin main`
