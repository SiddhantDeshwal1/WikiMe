# Frontend Web Architecture & Implementation Specification for Authentication

> **Service Target:** `wikime-web` (Presentation Edge & Next.js 15 Client)  
> **Status:** Implemented Specification for Public Home (`/`), Login, Email OTP Signup, OAuth 2.0 / OIDC Callback, Connected Accounts & In-Memory Session Hydration  
> **Document Location:** `services/wikime-web/docs/LOGIN_WEB_REQUIREMENTS.md`

---

## 1. Web Client Responsibilities

In `wikime-web`, the presentation and authentication layer manages the public `/` home page, password login, verified email OTP registration, Google/GitHub OAuth sign-in, capability gating, and connected account management under one shared session model:

1. **Public Home Page (`/`) & Authenticated Workspace Entry (`/chat`):**
   - `/` (`app/page.tsx` + `components/home/LandingPage.tsx`) is a public landing surface visible to **both guests and signed-in users** without blocking first paint.
   - Guests see sign-in/get-started CTAs (`/login`, `/signup`) and an honest preview/live capability framing of the **Capture → Organize → Recall** workflow (clearly labeling simulated preview artifacts vs. live workspace features).
   - When signed in, the `/` primary CTA switches to **`Open WikiMe`**, routing directly into `/chat` (the authenticated workspace entry).
2. **Unified `/login` & `/signup` Surfaces & Capability Gating:**
   - Both pages share `SocialAuthButtons` (`Continue with Google`, `Continue with GitHub`), validated email/password forms, and direct cross-navigation links (`/login` <-> `/signup`).
   - Auth entrypoints query `GET /api/v1/auth/capabilities` so Google, GitHub, and email signup options are honestly gated to what is enabled on the backend.
   - **No guest or demo bypass buttons exist anywhere in the client.** Every authenticated dashboard route (`/chat`, `/triage`, `/conflicts`) requires a real backend-verified session.
3. **Two-Step Email OTP Registration (`/signup`):**
   - Submitting `SignupForm` (`display_name`, `email`, `password` `>= 8` chars) dispatches `POST /api/v1/auth/signup/start` and transitions inline to the 6-slot `OtpVerificationForm`.
   - Zero passwords or OTP digits are ever written to `localStorage`, `sessionStorage`, cookies, or URL query parameters.
4. **One-Use OAuth Callback Exchange (`/auth/callback`):**
   - Consumes the 60-second one-use `code` returned from backend OAuth redirects via `POST /api/v1/auth/oauth/exchange`, hydrates `stores/authStore.ts` in memory, and navigates to `/chat`.
   - Renders explicit recovery guidance on callback errors, including existing-email collision (`error=email_collision`) instructions directing the user to sign in with their existing method first and link the provider from **Connected Accounts**.
5. **In-Session Login Modal (`components/auth/LoginModal.tsx`):**
   - Non-destructive modal overlay shown when an active session expires inside `/chat` or secondary drawers, preserving draft prompts and UI state while re-authenticating.
6. **Connected Accounts Management (`components/auth/ConnectedAccountsModal.tsx`):**
   - Accessible from the profile menu (`UserAvatar`), enabling authenticated linking (`POST /api/v1/auth/oauth/{provider}/link/start`) and confirmed safe unlinking (`DELETE /api/v1/auth/identities/{provider}`), while preventing removal of the user's last usable sign-in method (`LAST_SIGN_IN_METHOD`).
7. **In-Memory Store (`stores/authStore.ts`) & Single-Flight Refresh (`lib/apiClient.ts`):**
   - Short-lived `HS256` Access JWT (`15m` default) is held strictly in JavaScript memory (`stores/authStore.ts` — never `localStorage`, `sessionStorage`, or URLs).
   - Long-lived session rotation relies on the `HttpOnly; SameSite=Lax; Path=/api/v1/auth` cookie `wikime_refresh` sent via `credentials: 'include'`.

---

## 2. Component & Module Breakdown

### 2.1 Shared Social Auth Controls & Capability Gating (`components/auth/SocialAuthButtons.tsx`)
- Queries `GET /api/v1/auth/capabilities` so Google and GitHub buttons reflect live server configuration (`oauth.google.enabled`, `oauth.github.enabled`).
- Renders **Continue with Google** and **Continue with GitHub** actions on `/login`, `/signup`, and `LoginModal` when enabled.
- Navigates the browser to `{API_BASE_URL}/api/v1/auth/oauth/{provider}/start` (`google` | `github`), initiating the server-managed Authorization Code + PKCE (`S256`) + `wikime_oauth_state` cookie flow.

### 2.2 Full-Page Login (`app/(auth)/login/page.tsx` & `components/auth/LoginForm.tsx`)
- **Input Controls:**
  - Email input and password input with show/hide toggle and loading lock (`Loader2`).
  - `SocialAuthButtons` above/alongside the email/password divider and direct link to `/signup`.
- **Error Handling:**
  - Displays inline error alerts for `401 INVALID_CREDENTIALS`, `429` account lockout (`Retry-After` feedback after 5 failed attempts), and gateway reachability errors without offering any offline/guest bypass.

### 2.3 Email Signup & 6-Slot OTP Verification (`app/(auth)/signup/page.tsx`, `SignupForm.tsx`, `OtpVerificationForm.tsx`)
- **Step 1 — `SignupForm.tsx`:**
  - Validates `display_name`, `email`, and `password` (`>= 8` characters).
  - Handles `409 EMAIL_ALREADY_EXISTS` (with a direct link to `/login`), `429` daily send caps, and `503 EMAIL_DELIVERY_FAILED`.
- **Step 2 — `OtpVerificationForm.tsx`:**
  - 6 individual numeric OTP slots supporting auto-advance, ArrowLeft/ArrowRight navigation, Backspace correction, and full 6-digit clipboard paste.
  - 60-second resend countdown timer wired to `POST /api/v1/auth/signup/resend` (`429 RESEND_COOLDOWN`).
  - Explicit UI states for wrong code (`400 OTP_INVALID`), expired challenge (`400 OTP_EXPIRED`), and max-attempt lockout (`429 OTP_MAX_ATTEMPTS`, allowing return to restart signup).
  - On `POST /api/v1/auth/signup/verify` success, populates `authStore` from `TokenResponse` and routes to `/chat`.

### 2.4 OAuth Session Exchange Route (`app/(auth)/auth/callback/page.tsx`)
- Reads `code`, `provider`, `intent`, and `error` query parameters (never tokens).
- **Success Path:** Calls `POST /api/v1/auth/oauth/exchange` (`{ code }`, `credentials: 'include'`), stores `{ access_token, user, workspace }` in `authStore`, and navigates to `/chat`.
- **Error & Collision Recovery Path:**
  - When `error=email_collision`, explains that an account with the same email already exists and instructs the user to sign in via their existing password or linked provider first, then connect Google/GitHub from **Profile -> Connected Accounts**.
  - Handles expired/invalid exchange codes or cancelled provider flows with direct links back to `/login` or `/signup`.

### 2.5 Connected Accounts Modal (`components/auth/ConnectedAccountsModal.tsx` & `UserAvatar`)
- Opened from the authenticated `UserAvatar` profile menu.
- Calls `GET /api/v1/auth/identities` to inspect connected providers (`google`, `github`), `has_password`, and `can_unlink`.
- **Link Action:** Calls `POST /api/v1/auth/oauth/{provider}/link/start` with `Authorization: Bearer <accessToken>` and `credentials: 'include'`, then redirects browser to the returned `authorization_url`.
- **Unlink Action:** Prompts confirmation and calls `DELETE /api/v1/auth/identities/{provider}`. Disables unlinking (and surfaces `400 LAST_SIGN_IN_METHOD` protection) when disconnecting would leave the user with zero usable sign-in methods.

### 2.6 In-Session Login Modal (`components/auth/LoginModal.tsx`)
- Triggered when `lib/api.ts` cannot silently rotate an expired session during an active `/chat` workspace session.
- Preserves unsent chat composer text, conversation state, and open drawers behind a backdrop-blur modal; updates `authStore` in place upon re-authentication.

### 2.7 Public Home (`app/page.tsx`, `LandingPage.tsx`), API Client (`lib/apiClient.ts`), Store (`stores/authStore.ts`) & Guard (`providers/AuthGuard.tsx`)
- **`app/page.tsx` & `components/home/LandingPage.tsx`:**
  - Public entry route `/` rendered immediately for guests and signed-in users alike.
  - Displays honest preview/live capability framing (explicitly noting simulated walkthrough previews vs. live backend-backed workspaces) and switches the primary hero/header CTA to **`Open WikiMe`** (`/chat`) when `isAuthenticated` is true.
- **`lib/apiClient.ts`:**
  - Always sends `credentials: 'include'` for `/api/v1/auth/*` cookie rotation and attaches `Authorization: Bearer <accessToken>`, `X-Workspace-Id`, and `X-Org-Id` from memory.
  - Exposes `fetchAuthCapabilities()` (`GET /api/v1/auth/capabilities`) for `/login` and `/signup`.
  - Uses a **single-flight refresh mutex** so concurrent `401` responses share one `POST /api/v1/auth/refresh` request before retrying or opening `LoginModal` / redirecting to `/login`.
- **`stores/authStore.ts`:**
  - Holds `accessToken`, `user` (`id`, `email`, `display_name`, `is_active`), `workspace` (`id`, `org_id`, `name`, `role`), `isAuthenticated`, `authChecked`, `isBootstrapping`, and `isLoginModalOpen` purely in memory (Zustand without persist middleware).
- **`providers/AuthGuard.tsx`:**
  - Invokes `bootstrapSession()` / `refreshSession()` (`POST /api/v1/auth/refresh`) on mount without blocking first paint on `/`.
  - Treats `/` as public (accessible to both guests and authenticated users without redirecting either away), `/login` and `/signup` as guest-only routes (redirecting signed-in users to `/chat`), `/auth/callback` as callback-exempt, and `/chat`, `/triage`, `/conflicts` as protected routes redirecting unauthenticated visitors to `/login`.

---

## 3. Technology Stack & Key Libraries

| Layer | Technology | Version | Purpose |
| :--- | :--- | :--- | :--- |
| **Framework** | Next.js (App Router) | `15.5.29` | Public home (`/`), `(auth)` (`/login`, `/signup`, `/auth/callback`), and `(dashboard)` (`/chat`, `/triage`, `/conflicts`). |
| **UI Library** | React | `19.3.1` | Controlled OTP inputs, modal state, and async transitions. |
| **Styling** | Tailwind CSS | `v4.0.0` | OLED Black design tokens (`#000000`, `#0D0D10`, `#16161B`, `#3B82F6` primary/focus, `#22C55E` verification/success, `#EF4444` error) + `prefers-reduced-motion` support. |
| **Icons** | Lucide React | `^1.16.0` | Minimal outline icons (`Brain`, `Loader2`, `AlertCircle`, `Eye`, `EyeOff`, `Link2`, `Unlink`). |
| **State** | Zustand | `^5.0.0` | Strictly in-memory `authStore` with zero browser-storage token persistence. |
