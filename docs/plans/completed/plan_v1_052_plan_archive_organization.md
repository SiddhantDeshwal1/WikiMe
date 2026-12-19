# V1_052 — Plan Archive Organization & Planning Rules

**Author/Assignee:** @siddhantdeshwal1
**Status:** Completed
**Task ID:** `V1_052`

## Execution protocol

Complete phases and checkboxes in order. A checkbox is complete only after its change is verified. Do not start a later phase until all checkboxes in the current phase are checked. Keep documentation aligned with the implementation as each phase is completed.

## Phase 0 — Register and load the task

- [x] Register V1_052 in `docs/PROGRESS.md` with actionable scope and acceptance criteria.
- [x] Add V1_052 alongside active V1_033 and V1_044 in `SPRINT.md`, preserving completed V1_049 and V1_050 and recording the start timestamp.
- [x] Keep this plan in `docs/plans/ongoing/` and verify its Markdown checklist structure.

## Phase 1 — Inventory and classify existing plans

- [x] Inventory all 54 Markdown plan files in the workspace, including the newly registered V1_051 plan.
- [x] Classify each plan using the latest registered task status. Ongoing: AI_PLAN, V1_033, V1_044, V1_052. Pending: V1_046 and V1_051. The other 48 plans record completed or superseded work, including V1_049, the model-routing V1_050, obsolete authentication drafts, V1_017, V1_039, and V1_040.
- [x] Check duplicate basenames before moving; none were found. Preserve current links and repair relative link targets after relocation.

## Phase 2 — Establish the canonical plan archive

- [x] Create `docs/plans/completed/`, `docs/plans/pending/`, and `docs/plans/ongoing/`.
- [x] Move all 54 inventoried Markdown plan documents into exactly one status directory without changing their substantive plan content.
- [x] Update references to moved plans in progress, sprint, and existing linked documentation; targeted link verification found no broken plan links.
- [x] Verify that no Markdown plan remains outside the three canonical directories (`48` completed, `2` pending, `4` ongoing).

## Phase 3 — Update planning governance and supporting docs

- [x] Update `RULES.md` so all plans are Markdown files under `docs/plans/{completed,pending,ongoing}/` and are moved between directories as their status changes.
- [x] Define the required plan shape: multiple phases, multiple actionable checkbox steps per phase, sequential execution, and no advancement until every current-phase checkbox is verified and checked.
- [x] Require affected documentation to be updated alongside implementation; retain existing authoritative designs, and remove or replace obsolete documentation only when its current replacement is linked and verified.
- [x] Add a directory guide in `docs/plans/README.md` and reconcile active plan references in `docs/PROGRESS.md` and `SPRINT.md`.
- [x] Replace stale unchecked AI service roadmap milestones with current status and links to the approved design, preserving the V1_044 release gate and existing canonical AI design documents.

## Phase 4 — Verify, summarize, commit, and push

- [x] Verify the 54-plan inventory and 48/2/4 classification, confirm no plan remains outside `docs/plans/`, and run a scoped local-link audit (`0` broken links across 59 Markdown files); `git diff --check` passes.
- [x] Set V1_052 completion metadata and update the task and sprint checklists after all prior steps pass (`Finished: 2026-12-19 20:03:30`).
- [x] Prepare multiple feature-grouped commits using the repository `git-commit` workflow and `GENAI=YES` formatting (`df80bb7`, `d88b168`).
- [x] Push the V1_052 commits to `origin` and verify the remote branch contains them (`d88b168` matched `origin/main`).
- [x] Move this completed plan from `ongoing/` to `completed/` and update references after implementation is complete.
