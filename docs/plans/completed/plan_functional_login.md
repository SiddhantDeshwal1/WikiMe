# Plan: Functional Login & Authentication Architecture (Task V1_008)

> **Document Status:** Planned (Awaiting User Sign-off)  
> **Target Task:** `V1_008: Client Authentication & Session Persistence (STEP_07_07)`  
> **Cross-Repo Specifications:**
> - Backend: [`../wikime-backend/docs/LOGIN_API_REQUIREMENTS.md`](../../../services/wikime-backend/docs/LOGIN_API_REQUIREMENTS.md)
> - Database: [`../wikime-db/docs/LOGIN_DB_REQUIREMENTS.md`](../../../services/wikime-db/docs/LOGIN_DB_REQUIREMENTS.md)
> - Web Client: [`docs/LOGIN_WEB_REQUIREMENTS.md`](../../../services/wikime-web/docs/LOGIN_WEB_REQUIREMENTS.md)

---

### Phase 1: Authentication DTOs & API Contracts
- [ ] Add auth payloads and response interfaces to `lib/dtos.ts` (`LoginPayloadDTO`, `AuthResponseDTO`, `RefreshResponseDTO`, `UserProfileDTO`)
- [ ] Add `ApiError` class with status codes, error details, and typed responses

### Phase 2: Gateway API Client & Single-Flight Interceptor
- [ ] Create `lib/api.ts` with typed methods (`get`, `post`, `put`, `delete`)
- [ ] Implement `credentials: 'include'` and header attachment (`Bearer`, `X-Workspace-Id`, `X-Session-Id`)
- [ ] Implement single-flight async mutex for 401 refresh coordination and queued replay

### Phase 3: Auth Store Refinement
- [ ] Update `stores/authStore.ts` with `isLoginModalOpen`, `isBootstrapping`, and `avatarUrl`
- [ ] Add `openLoginModal()`, `closeLoginModal()`, `bootstrapSession()`, and `logout()` actions

### Phase 4: Full-Page Login & Popup Modal Implementation
- [ ] Update `components/auth/LoginForm.tsx` with live API call, error banner, and demo fallback
- [ ] Implement `components/auth/LoginModal.tsx` popup dialog for in-place re-authentication
- [ ] Mount `LoginModal` in dashboard layout (`components/layout/AppShell.tsx`)

### Phase 5: Session Bootstrap & AuthGuard Provider
- [ ] Implement `providers/AuthGuard.tsx` with silent refresh hydration
- [ ] Wrap dashboard routes in `AuthGuard`
- [ ] Wire user menu logout button (`components/layout/UserAvatar.tsx`) to trigger `authStore.logout()`

### Phase 6: Verification & Build Gate
- [ ] Run `pnpm tsc --noEmit` to verify type safety
- [ ] Run `pnpm build` to verify production bundle compilation
- [ ] Verify login form submission, demo fallback, and popup modal behavior
