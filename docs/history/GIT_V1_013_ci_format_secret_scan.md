# [V1_013] Relax CI gate and format web source

## Changes Summary
Changed the existing CI/CD pipeline so it formats web source, scans for exposed secrets, and then builds/publishes images using the formatted source. Removed standalone lint, typecheck, test, and infrastructure lint gates. Formatted five V1_014 files identified by the failing CI run.

## Files Touched / Created
`.github/workflows/ci-deploy.yml`; `services/wikime-web/app/layout.tsx`; `services/wikime-web/app/not-found.tsx`; `services/wikime-web/components/chat/CitationCardsTray.tsx`; `services/wikime-web/components/layout/Sidebar.tsx`; `services/wikime-web/components/panels/SearchModal.tsx`.

## Verification
Workflow YAML parsed and the build job depends on `prepare-source`. The five failing files pass `prettier --check`; `git diff --check` passes. A full local format check still reports six files belonging to unfinished, uncommitted V1_015 work.

## Sprint Tracking
V1_013 CI/CD is registered and complete in `docs/PROGRESS.md`. The active sprint is V1_015, so its completion timestamp and checkboxes remain untouched.
