# Agent & Engineering Guidelines

- **Mandatory:** Read [`RULES.md`](RULES.md), [`docs/PROGRESS.md`](docs/PROGRESS.md), and [`SPRINT.md`](SPRINT.md) first, and follow all governance rules before starting work.

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:

- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:

- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:

- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:

- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make them pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:

```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

## 5. Structured Execution Loop (Strict Checklists & HITL)

**Plan first, execute sequentially, never skip steps.**

1. **Understand, Check Progress & Clarify:**
   - **Strict Registration Check:** Inspect `docs/PROGRESS.md`. Every task must exist in `docs/PROGRESS.md` before it can be loaded into `SPRINT.md` or started. If not found, strictly stop and ask the user to register it first.
   - If a similar task exists, inform the user (e.g., _"Found task V1_005 similar to your request, should I load it into SPRINT.md?"_).
   - **Assignment Conflict Check:** If `SPRINT.md` already has an active task assigned, ask the user whether to add alongside it, replace it, or complete the current one. If replaced and unfinished, move it back to `docs/PROGRESS.md` with a `NOTE:` explaining what was done and why it was paused (ask user for details).
   - **Load into `SPRINT.md`:** Load active task into root `SPRINT.md` with mandatory metadata: `Author/Assignee: @siddhantdeshwal1`, `Task ID & Name`, `Started: YYYY-MM-DD HH:MM:SS`, and actionable checkboxes. `SPRINT.md` is never moved to history.
2. **Create a `plan_*.md` File:** Before touching or modifying any code/files, always create a `plan_<task>.md` file in the working directory:
   - Break the task into distinct **Phases**.
   - Under each phase, list discrete, actionable steps formatted with checkboxes (`- [ ]`).
3. **Strict Sequential Execution:**
   - Work through checkboxes one at a time.
   - **Strict rule:** Never proceed to the next step until all preceding checkboxes are fully executed, verified, and checked off (`- [x]`).
4. **Human-in-the-Loop (HITL) on Blockers:**
   - If any issue, implementation blocker, or unexpected behavior arises, stop immediately and ask the user.
   - Never attempt speculative fixes or bypass an uncompleted/failing checkbox.
5. **Post-Task Completion & Commits:**
   - Once all checkboxes in `plan_*.md` are verified, notify the user of successful completion.
   - When the user requests to stage, commit, or push changes, invoke the `git-commit` skill to handle task ID validation against `docs/PROGRESS.md`, sprint timestamps in `SPRINT.md`, `GIT.md` change summary generation, strict commit formatting (`GENAI=YES/NO`), committing, and archiving.
   - Before any `git push`, follow `RULES.md` §6 and run `bash scripts/ci/pre-push-check.sh` (add `--with-e2e` for web chat/routing/upload/E2E changes, or `--all` for cross-service changes). Keep `AGENTS.md` and `GEMINI.md` byte-identical (`diff -u AGENTS.md GEMINI.md`). After pushing to `origin/main`, monitor CI to completion via `gh run watch --exit-status`.

## 6. Secrets, Naming & OCI Vault Guardrails

- **No Plaintext Secrets Anywhere:** Never store passwords, API keys, JWT secrets, password hashes, or private keys in git, docs, logs, or unencrypted code. Production secrets live exclusively in OCI Vault `alpha-vault-01`.
- **`infra/config/oci-secrets.json` Active-Only Rule:** Must contain **only** secrets actively used by WikiMe right now. Never pre-declare disabled OAuth keys, future databases, or unrelated global keys.
- **Strict Server Naming (`alpha-home-01`):** The host server name is strictly `alpha-home-01` (never `alpha-home-server`). OCI secret names must follow `alpha-home-01-wikime-<key>`.
- **Key, Secret, Vault & SSH Requests:** Load [`.agents/skills/manage-secrets/SKILL.md`](.agents/skills/manage-secrets/SKILL.md), never generate or log plaintext secrets, provide **laptop-only** `oci-secret-add` commands for Vault changes, and provide read-only host `--check-only` verification commands.

## 7. Documentation & Progressive Skills Index

| Domain | Canonical Paths |
| --- | --- |
| Architecture | [`docs/architecture/overview.md`](docs/architecture/overview.md), [`docs/architecture/network.md`](docs/architecture/network.md), [`docs/architecture/servers.md`](docs/architecture/servers.md) |
| Authentication & Vault | [`docs/authentication/README.md`](docs/authentication/README.md), [`docs/authentication/vault.md`](docs/authentication/vault.md), [`docs/authentication/ssh.md`](docs/authentication/ssh.md) |
| Auth & Secret Runbooks | [`docs/authentication/runbooks/add-secret.md`](docs/authentication/runbooks/add-secret.md), [`docs/authentication/runbooks/remove-secret.md`](docs/authentication/runbooks/remove-secret.md), [`docs/authentication/runbooks/rotate-secret.md`](docs/authentication/runbooks/rotate-secret.md), [`docs/authentication/runbooks/manage-access.md`](docs/authentication/runbooks/manage-access.md) |
| Database Operations | [`docs/database/README.md`](docs/database/README.md), `services/wikime-db/docs/` |
| Deployment & Infrastructure | [`docs/deployment/README.md`](docs/deployment/README.md), [`infra/README.md`](infra/README.md), [`.github/workflows/ci-deploy.yml`](.github/workflows/ci-deploy.yml) |
| Service Docs | `services/wikime-web/docs/`, `services/wikime-backend/docs/`, `services/wikime-ai/docs/`, `services/wikime-db/docs/` |
| Auth & Secret Scripts | `scripts/authentication/` |
| Pre-Push CI Parity Gate | `scripts/ci/pre-push-check.sh` |
| Progressive Skills | [`.agents/skills/manage-secrets/SKILL.md`](.agents/skills/manage-secrets/SKILL.md), [`.agents/skills/manage-database/SKILL.md`](.agents/skills/manage-database/SKILL.md), [`.agents/skills/deploy-service/SKILL.md`](.agents/skills/deploy-service/SKILL.md), [`.agents/skills/git-commit/SKILL.md`](.agents/skills/git-commit/SKILL.md), [`.agents/skills/interviewready-low-level-design/SKILL.md`](.agents/skills/interviewready-low-level-design/SKILL.md) |

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.
