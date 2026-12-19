# Plan: Functional Authentication & Session Persistence (Task V1_008)

> **Document Status:** Planned (Awaiting User Sign-off)  
> **Target Task:** `V1_008: Client Authentication & Session Persistence (STEP_07_07)`  
> **Backend Reference Note:** [`docs/BACKEND_AUTH_REQUIREMENTS.md`](../../../services/wikime-web/docs/BACKEND_AUTH_REQUIREMENTS.md)

---

### Phase 1: Authentication DTOs & Contracts
- [ ] Add auth payload DTOs to `lib/dtos.ts` (`LoginPayloadDTO`, `RegisterPayloadDTO`, `AuthResponseDTO`, `RefreshTokenResponseDTO`, `UserProfileDTO`, `WorkspaceDTO`)
- [ ] Add `ApiErrorDTO` with structured validation and rate-limit details

### Phase 2: Gateway API Client & Refresh Interceptor
- [ ] Create `lib/api.ts` with base URL configuration (`process.env.NEXT_PUBLIC_API_GATEWAY_URL || 'http://localhost:8000'`)
- [ ] Implement typed `get`, `post`, `put`, `delete` methods with `credentials: 'include'`
- [ ] Implement request interceptor attaching Bearer token and tenant headers (`X-Workspace-Id`, `X-Org-Id`, `X-Session-Id`)
- [ ] Implement response interceptor with 401 refresh mutex and queued replay mechanism

### Phase 3: Auth Store Refinement
- [ ] Add `isBootstrapping` and `isAuthenticating` flags to `stores/authStore.ts`
- [ ] Implement `logout` action coordinating `POST /api/v1/auth/logout` and memory cleanup
- [ ] Implement `bootstrapSession` method that triggers silent refresh on app startup

### Phase 4: Wire LoginForm & RegisterForm
- [ ] Connect `components/auth/LoginForm.tsx` to `apiClient.post('/api/v1/auth/login')`
- [ ] Add offline/network failure banner with option to proceed in Demo/Mock Mode
- [ ] Connect `components/auth/RegisterForm.tsx` to `apiClient.post('/api/v1/auth/register')`
- [ ] Ensure loading spinners and field-level validation errors are displayed

### Phase 5: Session Bootstrap & Navigation Protection
- [ ] Create `providers/AuthGuard.tsx` to manage silent refresh on browser reload
- [ ] Wrap dashboard views in `AuthGuard` while keeping `/login` and `/register` accessible
- [ ] Add Sign Out trigger in user menu (`components/layout/UserAvatar.tsx`)

### Phase 6: Build Gate & Verification
- [ ] Run `pnpm tsc --noEmit` to verify type safety
- [ ] Run `pnpm build` to verify Next.js production bundle compilation
- [ ] Verify test login, mock fallback, and silent refresh simulation
