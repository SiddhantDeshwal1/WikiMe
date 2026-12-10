# Current Sprint

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_022 - Gemini-style Dashboard Shell, Sidebar & Composer Redesign
- **Started:** 2026-12-09 19:57:00
- **Finished:** 2026-12-09 20:18:00

## Sprint Checklist

- [x] Phase 0: Register `V1_022` in `docs/PROGRESS.md`, load `SPRINT.md`, create `services/wikime-web/plan_v1_022_gemini_shell.md`
- [x] Phase 1: Add `--gx-*` tokens, `uiStore` sidebar/composer-mode state, font weight 300
- [x] Phase 2: Rebuild `AppShell`, `Sidebar` (rail/expanded), `TopActions`, `UserAvatar`
- [x] Phase 3: Build `Hero`, adaptive `ChatComposer`, `ThinkMenu`, `ModeSwitcher`; update chat page
- [x] Phase 4: Add tests, update `FRONTEND_DESIGN.md`, verify lint/typecheck/test/build + screenshots
- [x] Phase 5: Commit, push to `origin main`, watch GitHub workflows

---

## Parallel Sprint Task: V1_023

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_023 - Enable Google OIDC Login in Production
- **Started:** 2026-12-09 20:12:00
- **Finished:** 2026-12-09 20:14:45

### Sprint Checklist (`V1_023`)

- [x] Phase 0: Register `V1_023` in `docs/PROGRESS.md`, add alongside `V1_022` in `SPRINT.md`, and create `plan_v1_023_google_login.md`
- [x] Phase 1: Enable Google OAuth client ID/flag in `main.yml`, map active `GOOGLE_CLIENT_SECRET` in `oci-secrets.json`, and strip OAuth flags from `worker.env` in `fetch-oci-secrets.py`
- [x] Phase 2: Add OCI fetcher/naming unit tests and verify backend OIDC config readiness
- [x] Phase 3: Update `docs/authentication/vault.md` and `infra/README.md` active inventories
- [x] Phase 4: Run all local infra, syntax, and auth verification checks
- [x] Phase 5: Selectively commit `V1_023`, push to `origin main`, and watch GitHub Actions workflows pass

## V1_024: Smooth, Lightweight UI Motion

- **Author/Assignee:** @siddhantdeshwal1
- **Started:** 2026-12-09 20:42:57
- [x] Shared motion and interaction migration
- [x] Browser and frontend verification
- [x] Commit, push, and Actions verification

- **Implementation finished:** 2026-12-09 20:55:36
- Verification: 59 unit tests, 13 production-browser tests, build, typecheck, formatting and lint (zero errors).

- **Finished:** 2026-12-10 05:57:06
- Implementation release: `b56d032`; all nine jobs passed in [Actions run 48403249004](https://github.com/SiddhantDeshwal1/WikiMe/actions/runs/48403249004).

---

## V1_025: Add InterviewReady Low Level Design Skill

- **Author/Assignee:** @siddhantdeshwal1
- **Task:** V1_025 - Add InterviewReady Low Level Design Skill
- **Started:** 2026-12-10 12:32:41
- **Finished:** 2026-12-10 12:33:30

### Sprint Checklist (`V1_025`)

- [x] Phase 0: Register `V1_025` in `docs/PROGRESS.md`, load into `SPRINT.md`, and create `plan_v1_025_add_lld_skill.md`
- [x] Phase 1: Copy full `interviewready-low-level-design` skill into `.agents/skills/interviewready-low-level-design/`
- [x] Phase 2: Update progressive skills lists in `RULES.md`, `AGENTS.md`, and `GEMINI.md`
- [x] Phase 3: Run parity, infra/auth validation, and git tracking verification
- [x] Phase 4: Commit (`GENAI=YES`), archive `GIT_V1_025.md` and `plan_v1_025_add_lld_skill.md`, and push to `origin main`
