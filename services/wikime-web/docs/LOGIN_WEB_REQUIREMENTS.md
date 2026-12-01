# Frontend Web Architecture & Implementation Specification for Login

> **Service Target:** `wikime-web` (Presentation Edge & Next.js 15 Client)  
> **Status:** Specification Note for Login Page, Popup Modal, State & Session Hydration  
> **Document Location:** `docs/LOGIN_WEB_REQUIREMENTS.md`

---

## 1. Web Client Responsibilities

In `wikime-web`, authentication handles:
1. **Full-page Login Interface (`/login`):** Validated form input, live API gateway dispatch, error alerts, and demo/mock mode fallback.
2. **In-Session Login Modal / Popup (`components/auth/LoginModal.tsx`):** Unobtrusive modal dialogue appearing if an active session expires while in `/chat` or secondary views, preserving ongoing user prompts and drafts without navigation.
3. **API Client with Single-Flight Refresh Interceptor (`lib/api.ts`):** Centralized HTTP fetch wrapper that attaches Bearer tokens, workspace headers, credentials, and transparently handles 401s via an async mutex lock.
4. **In-Memory Store (`stores/authStore.ts`):** Zero disk/localStorage persistence of sensitive access tokens to prevent XSS exfiltration.
5. **Session Hydration & Auth Guard (`providers/AuthGuard.tsx`):** Seamless bootstrap of session via `POST /api/v1/auth/refresh` on application mount.
6. **Graceful Offline Notice:** When `wikime-backend` is not running, alerts the developer cleanly and offers an instant Guest/Demo Bypass.

---

## 2. Component Breakdown

### 2.1 Full-Page Login Form (`components/auth/LoginForm.tsx`)
- **Input Controls:**
  - Email field with RFC 5322 regex validation.
  - Password field with minimum length check (6+ characters) and show/hide toggle.
  - Remember Me toggle (switches refresh cookie persistence duration).
  - Submit button with animated `Loader2` spinner and disabled state during network call.
- **Error Handling:**
  - Inline error alert box displaying HTTP 401 (`"Incorrect email or password"`), HTTP 429 (`"Too many attempts, please wait 60 seconds"`), or connection failure (`"Gateway offline: Demo mode available"`).
- **Guest / Demo Mode Button:**
  - One-click bypass for instant offline testing without needing a live backend database.

### 2.2 Login Modal / Popup (`components/auth/LoginModal.tsx`)
- **Trigger Conditions:**
  - When `lib/api.ts` refresh interceptor fails to renew the token.
  - When a guest user attempts a protected action (e.g., submitting dead report resolution or resolving conflicts).
- **UX Features:**
  - Backdrop blur overlay on top of current view.
  - Keeps conversation state, draft composer input, and active drawer open behind the modal.
  - On successful sign-in, updates `authStore` and closes the modal without re-rendering or wiping user inputs.

### 2.3 API Gateway Client & Interceptor (`lib/api.ts`)
- Configured to point to `process.env.NEXT_PUBLIC_API_GATEWAY_URL || 'http://localhost:8000'`.
- Default options: `credentials: 'include'` (ensures cross-origin transmission of `HttpOnly` refresh cookie).
- Headers attached automatically:
  - `Authorization: Bearer <accessToken>` (from `authStore`).
  - `X-Workspace-Id: <workspaceId>`.
  - `X-Org-Id: <orgId>`.
  - `X-Session-Id: <sessionId>`.
- **Single-Flight Refresh Mutex:**
  - When 3 parallel calls fail with 401 simultaneously:
  - Only the FIRST call initiates `POST /api/v1/auth/refresh`.
  - All other failing requests await the same refresh promise.
  - Upon token refresh, all failed calls are re-dispatched with the new Bearer token.
  - If refresh fails, triggers `openLoginModal()` or redirects to `/login`.

### 2.4 State Store (`stores/authStore.ts`)
- **State Fields:**
  - `accessToken: string | null` (held strictly in JavaScript memory)
  - `isAuthenticated: boolean`
  - `isBootstrapping: boolean` (true during initial page load silent refresh)
  - `userId: string`
  - `displayName: string`
  - `avatarUrl: string | null`
  - `workspaceId: string`
  - `orgId: string`
  - `isLoginModalOpen: boolean`
- **Actions:**
  - `setAuth(token, user, workspace)`
  - `clearAuth()`
  - `openLoginModal()` / `closeLoginModal()`
  - `bootstrapSession()` (dispatches silent refresh)
  - `logout()` (calls `POST /api/v1/auth/logout`, clears store, clears cookie)

### 2.5 Auth Guard Provider (`providers/AuthGuard.tsx`)
- Wraps dashboard routes in `app/(dashboard)/layout.tsx`.
- Displays minimal dark loading skeleton while `isBootstrapping` is true.
- If unauthenticated after bootstrap, redirects to `/login`.

---

## 3. Technology Stack & Key Libraries

| Layer | Technology | Version | Purpose |
| :--- | :--- | :--- | :--- |
| **Framework** | Next.js (App Router) | `15.5.29` | Server & Client Components, Route Groups (`(auth)`, `(dashboard)`). |
| **UI Library** | React | `19.3.1` | Form state, transitions, context hooks. |
| **Styling** | Tailwind CSS | `v4.0.0` | Monochromatic design system tokens (`#000000`, `#1B1B1B`, `#292929`). |
| **Icons** | Lucide React | `^1.16.0` | Minimal outline icons (`Brain`, `Loader2`, `AlertCircle`, `Eye`, `EyeOff`). |
| **State** | Zustand | `^5.0.0` | Lightweight in-memory state store with zero local storage leaks. |
