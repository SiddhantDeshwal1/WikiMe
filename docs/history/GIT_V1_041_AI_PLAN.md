# [V1_041] AI implementation plan on dev

## Scope

Create docs/AI_PLAN.md as a detailed executable plan, not runtime implementation. It contains 13 phases, 30 stages, and 147 unchecked tasks/gates. Link canonical architecture and prompt docs, and record the documentation follow-up in PROGRESS.md. No SPRINT.md changes.

## Files

- docs/AI_PLAN.md
- docs/architecture/text-knowledge-design.md
- docs/architecture/text-knowledge-prompts.md
- docs/PROGRESS.md (only V1_041 documentation follow-up)

## Validation

Checked unique sequential task IDs, task numbering, stage exit gates, all-runtime-unchecked status, local Markdown links, fenced blocks, and staged whitespace. Reviewed source/version, conflict, mixed-corpus, verification, migration, and historical-query consistency. No runtime tests required for the documentation-only artifact.

## Branch policy

User confirmed GitHub dev only: no merge to main and no live deployment. Existing ci-deploy.yml triggers pushes only on main; PRs targeting main and manual dispatch remain separate triggers. No workflow modification or bypass is necessary. Push dev explicitly without creating a main PR.

## Isolation

Concurrent V1_042 UI/infra/sprint edits remain outside this commit. PROGRESS.md staged from HEAD plus only this plan's line.
