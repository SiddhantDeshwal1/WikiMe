# Implementation Plan: [V1_011] Monorepo Consolidation & Multi-Container Docker Orchestration

## Phase 1: Governance, Documentation & Git Boundary Updates
- [x] Step 1.1: Update `.gitignore` to remove `/services/*` and allow direct tracking of all services under master Git.
- [x] Step 1.2: Remove references to external `wikime-web.git` URL in `docs/PROGRESS.md` and `README.md`.
- [x] Step 1.3: Update architecture sections in `docs/PROGRESS.md` and `README.md` to define the 1-master monorepo model with 4 containerized services.
- [x] Step 1.4: Update PlantUML architecture diagram `docs/diagrams/high_level_design.puml` reflecting container boundaries.

## Phase 2: Parallel Service Scaffolding & Containerization
- [x] Step 2.1: Scaffold `services/wikime-web` (Next.js, Tailwind CSS, Dockerfile, package.json, landing page/chat UI skeleton).
- [x] Step 2.2: Scaffold `services/wikime-backend` (FastAPI, Dockerfile, requirements.txt, healthcheck, CORS, routing skeleton).
- [x] Step 2.3: Scaffold `services/wikime-ai` (FastAPI/LiteLLM, Dockerfile, requirements.txt, healthcheck, mock inference stubs).
- [x] Step 2.4: Scaffold `services/wikime-db` (Database migration & readiness runner, Dockerfile, requirements.txt, healthcheck).

## Phase 3: Root Docker Orchestration & Environment Configuration
- [x] Step 3.1: Create root `docker-compose.yml` orchestrating all 4 service containers and 3 datastores (PostgreSQL 16, Redis Stack, Qdrant).
- [x] Step 3.2: Create root `.env.example` documenting all service ports, environment variables, and connection strings.

## Phase 4: Verification & Git Index Audit
- [x] Step 4.1: Validate `docker-compose.yml` syntax and configuration via podman compose.
- [x] Step 4.2: Build and test container images for each of the 4 services.
- [x] Step 4.3: Audit master Git status to ensure all files in `services/` are tracked directly without submodules.
