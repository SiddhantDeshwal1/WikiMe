# Commit Summary — `[V1_037]` Self-Hosted Font Fix (`next/font/local`)

## Task ID & Title
`[V1_037]` Homepage Redesign — CI Docker Build Fix (`next/font/local`)

## Root Cause Identified
- In GitHub Actions run `48946404966`, job `150543945752` (`Build Native Images (wikime-web / amd64)`) failed inside `RUN pnpm build` on `components/ui/ghost-404-page.tsx` (`DM_Sans`) with:
  `TypeError: Cannot read properties of null (reading '1')` at `next/dist/compiled/@next/font/dist/google/loader.js:122:78` (`/\.(woff|woff2|eot|ttf|otf)$/.exec(googleFontFileUrl)[1]`).
- Fetching Google Fonts CSS over the network during `docker build` exposed the Next.js Google font loader to Google CDN edge URL responses without a trailing font extension.

## Changes Summary
- Downloaded the verified Latin `.woff2` font files (`IBM Plex Sans`, `IBM Plex Mono`, `Newsreader` normal/italic, `Inter`, `Signika`, `DM Sans`; `304K` total) into `services/wikime-web/app/fonts/`.
- Switched `services/wikime-web/app/layout.tsx`, `services/wikime-web/components/home/fonts.ts`, and `services/wikime-web/components/ui/ghost-404-page.tsx` from `next/font/google` to `next/font/local`, preserving identical CSS variables (`--font-ibm-plex-sans`, `--font-ibm-plex-mono`, `--font-marketing-serif`, `--font-marketing-sans`, `--font-signika`, `--font-dm-sans`) with zero build-time or runtime external font fetches.
- Added `next/font/local` mock in `services/wikime-web/vitest.setup.ts` and updated `services/wikime-web/docs/FRONTEND_DESIGN.md`.

## Files Touched / Created
- `services/wikime-web/app/fonts/*.woff2` (8 Latin `.woff2` assets)
- `services/wikime-web/app/layout.tsx`
- `services/wikime-web/components/home/fonts.ts`
- `services/wikime-web/components/ui/ghost-404-page.tsx`
- `services/wikime-web/vitest.setup.ts`
- `services/wikime-web/docs/FRONTEND_DESIGN.md`

## Verification
- `pnpm --dir services/wikime-web format:check` -> passed
- `pnpm --dir services/wikime-web lint` -> `0` errors (`1` pre-existing warning)
- `pnpm --dir services/wikime-web typecheck` -> exited `0`
- `pnpm --dir services/wikime-web test` -> `17` files, `122` tests passed
- `pnpm --dir services/wikime-web build` -> succeeded (`11/11` routes); `NO_GOOGLE_FONTS_IN_STATIC` verified
- `pnpm --dir services/wikime-web exec playwright test --workers=1` -> `29` passed
- `diff -u AGENTS.md GEMINI.md && ! test -e OPENCODE.md` -> passed
- `docker build -f services/wikime-web/Dockerfile services/wikime-web` -> `[+] Building 174.4s (19/19) FINISHED`
