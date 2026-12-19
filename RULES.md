# Project Rules

These rules apply to both developers and AI agents working on this project.

## 1. Documentation Organization
All documentation files must reside in the `docs/` directory. This includes, but is not limited to:
- Architecture specifications
- File structure overviews
- Core fundamentals and requirements
- Design docs and technical guides

## 2. Plans, Implementation Notes & Markdown Archiving
- Every task plan must be a Markdown file kept under exactly one status directory in `docs/plans/`: `completed/`, `pending/`, or `ongoing/`. Do not create task plans at the repository root, under `docs/history/`, or inside service directories.
- Put plans for active work in `docs/plans/ongoing/`, plans awaiting work or a decision in `docs/plans/pending/`, and move plans to `docs/plans/completed/` when their planned work is complete. Update plan links when moving a plan.
- Each plan must contain multiple phases, with multiple actionable steps in each phase, formatted as Markdown checkboxes (`- [ ]`). Execute phases and steps in order. Do not advance to the next step until the preceding step is implemented, verified, and checked (`- [x]`); do not advance to the next phase until all its checkboxes are complete.
- Keep affected documentation synchronized with implementation as work proceeds. When an approved design already covers the work, retain and link that design instead of creating a duplicate. Remove or replace obsolete documentation only after its replacement is available and references have been reconciled.
- Intermediate scratch notes and task-specific working notes that are not plans must be moved to `docs/history/` once they have served their purpose or implementation has concluded.

## 3. Progress Tracking & Sprint Workflow (`docs/PROGRESS.md` & `SPRINT.md`)

### A. Master Progress (`docs/PROGRESS.md`)
- All project roadmap items, ideas, and feature tasks must be maintained in `docs/PROGRESS.md` using checkbox format (`- [ ]`) with structured task IDs (e.g., `V1_001`, `V1_002`).
- **Strict Registration Policy:** Every task or feature must exist in `docs/PROGRESS.md` *before* it can ever be loaded into `SPRINT.md` or implemented.
  - If a user requests a feature that is not present in `docs/PROGRESS.md`, the agent must **strictly pause and ask the user** to define and register the task into `docs/PROGRESS.md` first.

### B. Task Intake & Assignment Conflicts
1. **Intake & Matching:**
   - Always search `docs/PROGRESS.md` first.
   - If a similar task exists, ask the user: *"Found task `V1_005` similar to your request, should I load it into SPRINT.md?"*
2. **Handling Existing / Assigned Tasks in `SPRINT.md`:**
   - If `SPRINT.md` already contains an active task assigned to a user:
     - The agent **must ask the user**: *"Task [ID: Name] is already active and assigned to @<user>. Should I add another task to the sprint, replace the current task, or finish the existing task first?"*
   - **Paused/Replaced Tasks:** If an unfinished task is replaced:
     - It must be moved back / marked paused in `docs/PROGRESS.md`.
     - Append a mandatory `NOTE:` under that task in `docs/PROGRESS.md` detailing:
       - What was completed so far.
       - Why it was paused / replaced.
     - The agent must explicitly ask the user for both pieces of information before updating `docs/PROGRESS.md`.

### C. Active Sprint Tracking (`SPRINT.md`)
- Maintained at the root of the project to actively track the current sprint.
- **Mandatory Task Metadata:**
  - **Assignee / Author:** Tagged with GitHub username (e.g., `Author/Assignee: @siddhantdeshwal1`).
  - **Task ID & Name:** (e.g., `Task: V1_005 - Memory Ingestion`).
  - **Timestamps:**
    - `Started: YYYY-MM-DD HH:MM:SS` (recorded when sprint begins).
    - `Finished: YYYY-MM-DD HH:MM:SS` (recorded when sprint work concludes, prior to commit).
  - **Checklists:** Actionable checklist of subtasks (`- [ ]`).
- **Retention Rule:** `SPRINT.md` is **never** moved to `docs/history/`. It remains actively tracked in the root directory.

## 4. Git Commits
All staging, pre-commit task verification against `docs/PROGRESS.md`, `GIT.md` change summary creation, commit message formatting, and post-commit archiving are delegated to the `git-commit` skill.

## 5. Secrets, Vault & Naming Governance
- **Vault-Only Secrets:** Production secrets live exclusively in OCI Vault `alpha-vault-01`. Never store plaintext passwords, API keys, JWT secrets, password hashes, or private keys in git, docs, logs, or unencrypted code.
- **`infra/config/oci-secrets.json` Active-Keys-Only Rule:** `infra/config/oci-secrets.json` must contain **only** secrets actively consumed by WikiMe right now. Never pre-declare disabled OAuth keys, future databases, or unrelated global keys.
- **Strict Server Naming (`alpha-home-01`):** The host server name is strictly `alpha-home-01` (never `alpha-home-server`). OCI secret names must follow the `alpha-home-01-wikime-<key>` convention.
- **Canonical Root Organization:**
  - `docs/`: Root architecture (`docs/architecture/`), authentication/Vault/SSH (`docs/authentication/` and `docs/authentication/runbooks/`), database (`docs/database/`), and deployment (`docs/deployment/`) documentation alongside `docs/PROGRESS.md` and `docs/history/`.
  - `scripts/`: Authentication and OCI Vault mapping/naming validation and host verification scripts (`scripts/authentication/`) alongside deployment and runtime scripts in `infra/scripts/`.
  - `.agents/skills/`: Single canonical directory for progressive agent skills (`manage-secrets`, `manage-database`, `deploy-service`, `git-commit`, `interviewready-low-level-design`).



