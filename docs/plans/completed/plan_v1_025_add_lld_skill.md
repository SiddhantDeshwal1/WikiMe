# Plan: V1_025 - Add InterviewReady Low Level Design Skill

## Phase 0: Governance & Registration
- [x] Register `V1_025: Add InterviewReady Low Level Design Skill` in `docs/PROGRESS.md`
- [x] Load `V1_025` into `SPRINT.md` with start timestamp
- [x] Create `plan_v1_025_add_lld_skill.md` before modifying skill/governance files

## Phase 1: Copy Skill into Canonical Directory
- [x] Copy full `interviewready-low-level-design` directory (`SKILL.md`, `README.md`, `references/`, `assets/`) into `.agents/skills/interviewready-low-level-design/`
- [x] Verify copied files match source with zero symlinks or ignored files

## Phase 2: Sync Governance Documentation
- [x] Add `interviewready-low-level-design` to canonical skills list in `RULES.md`
- [x] Add `.agents/skills/interviewready-low-level-design/SKILL.md` to Progressive Skills index in `AGENTS.md` and `GEMINI.md` identically

## Phase 3: Verification
- [x] Verify `diff -u AGENTS.md GEMINI.md` and `! test -e OPENCODE.md`
- [x] Run local `infra-check` validation and test scripts
- [x] Verify all copied files are tracked/unignored by Git for GitHub exposure

## Phase 4: Commit, Archive & Push
- [x] Mark `V1_025` complete in `SPRINT.md` (`Finished:` timestamp) and `docs/PROGRESS.md`
- [x] Generate `GIT.md` summary, commit with `GENAI=YES` format, and archive `GIT_V1_025.md` + `plan_v1_025_add_lld_skill.md` to `docs/history/`
- [x] Push commits to `origin main` and verify clean git state
