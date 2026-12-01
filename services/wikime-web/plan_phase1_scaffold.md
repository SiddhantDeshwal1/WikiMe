# Implementation Plan: Phase 1 — Project Scaffold & Toolchain Setup

- **Task**: `V1_002 - Project Scaffold & Design System Architecture (STEP_07_01) - Phase 1: Scaffold & Toolchain`
- **Assignee**: `@siddhantdeshwal1`
- **Started**: `2026-11-22 22:55:00`

---

## Phase 1: Scaffold & Toolchain Setup

### Step 1.1: Package & Toolchain Initialization
- [x] Initialize `package.json` with Next.js 15, React 19, and TypeScript dependencies
- [x] Configure `.npmrc` for pnpm hoisting and peer dependencies
- [x] Install base dependencies with `pnpm install`

### Step 1.2: Core Dependencies Installation
- [x] Install state & data libraries (`zustand`, `@tanstack/react-query`, `@tanstack/react-query-devtools`)
- [x] Install UI & iconography libraries (`next-themes`, `lucide-react`, `sonner`, `clsx`, `tailwind-merge`)
- [x] Install streaming & typography libraries (`@microsoft/fetch-event-source`, `react-markdown`, `remark-gfm`, `remark-math`, `rehype-katex`, `katex`, `shiki`, `@shikijs/rehype`)

### Step 1.3: Tailwind CSS v4 & Styling Setup
- [x] Configure Tailwind CSS v4 with PostCSS plugin (`@tailwindcss/postcss`)
- [x] Create `postcss.config.mjs`
- [x] Configure `app/globals.css` with Tailwind v4 `@import "tailwindcss";` and custom design tokens

### Step 1.4: App Router Structure & TypeScript Configuration
- [x] Configure `tsconfig.json` with strict mode, Next.js plugin, and `@/*` path alias
- [x] Create initial `app/layout.tsx` and `app/page.tsx`
- [x] Create `next.config.ts` with `output: 'standalone'` and API Gateway dev proxy rewrites
- [x] Create `.env.local` and `.env.production` templates

### Step 1.5: Production Dockerization
- [x] Create multi-stage `Dockerfile` (deps -> builder -> runner) using Node 22 Alpine
- [x] Create `docker-compose.yml` for containerized runtime
- [x] Create `.dockerignore`

### Step 1.6: Build & Verification Gate
- [x] Verify TypeScript compilation with `pnpm tsc --noEmit`
- [x] Verify production Next.js build with `pnpm build`
- [x] Verify Docker container build with `docker build -t wikime-web:phase1 .`
- [x] Verify container execution serving HTTP 200
