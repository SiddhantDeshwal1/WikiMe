import { create } from 'zustand';
import type { AuthSessionResponseDTO } from '@/lib/dtos';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';

type CacheClearListener = () => void;
const cacheClearListeners = new Set<CacheClearListener>();

export function registerSessionCacheClearer(listener: CacheClearListener): () => void {
  cacheClearListeners.add(listener);
  return () => {
    cacheClearListeners.delete(listener);
  };
}

export function clearSessionScopedCaches(): void {
  useChatStore.getState().resetChat();
  useIngestStore.getState().resetIngests();
  for (const listener of cacheClearListeners) {
    try {
      listener();
    } catch {
      // Ensure all registered caches/stores still reset
    }
  }
}

function getInitialSessionId(): string {
  if (typeof window !== 'undefined') {
    try {
      const stored = window.sessionStorage.getItem('wikime_session_id');
      if (stored) return stored;
      const newId =
        typeof crypto !== 'undefined' && crypto.randomUUID
          ? crypto.randomUUID()
          : 'sess_' + Math.random().toString(36).substring(2, 11);
      window.sessionStorage.setItem('wikime_session_id', newId);
      return newId;
    } catch {
      // Fallback if sessionStorage is disabled/blocked
    }
  }
  return typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID()
    : 'sess_' + Math.random().toString(36).substring(2, 11);
}

export interface UserProfile {
  userId?: string;
  id?: string;
  email?: string;
  displayName?: string;
  display_name?: string;
  name?: string;
}

export interface WorkspaceContext {
  workspaceId?: string;
  id?: string;
  workspaceName?: string;
  name?: string;
  orgId?: string;
  org_id?: string;
  role?: string;
}

export interface UserProfileStateUpdate {
  displayName?: string | null;
  shareTestingData?: boolean;
  privacyNoticeAcknowledged?: boolean;
  privacyNoticeAcknowledgedAt?: string | null;
}

export interface AuthState {
  accessToken: string | null;
  sessionId: string;
  userId: string | null;
  email: string | null;
  displayName: string | null;
  shareTestingData: boolean;
  privacyNoticeAcknowledged: boolean;
  privacyNoticeAcknowledgedAt: string | null;
  workspaceId: string | null;
  workspaceName: string | null;
  orgId: string | null;
  role: string | null;
  isAuthenticated: boolean;
  isBootstrapping: boolean;
  authChecked: boolean;

  setSession: (payload: AuthSessionResponseDTO) => void;
  setAuth: (
    token: string,
    user?: Partial<UserProfile>,
    workspace?: Partial<WorkspaceContext>,
  ) => void;
  setUserProfileState: (profile: UserProfileStateUpdate) => void;
  clearAuth: () => void;
  setBootstrapping: (val: boolean) => void;
  setAuthChecked: (val: boolean) => void;
  updateAccessToken: (token: string | null) => void;
  setSessionId: (sessionId: string) => void;
}

export const useAuthStore = create<AuthState>((set, get) => ({
  // Access token is strictly held in Zustand memory (never persisted to storage/cookies).
  accessToken: null,
  sessionId: getInitialSessionId(),
  userId: null,
  email: null,
  displayName: null,
  shareTestingData: false,
  privacyNoticeAcknowledged: true,
  privacyNoticeAcknowledgedAt: null,
  workspaceId: null,
  workspaceName: null,
  orgId: null,
  role: null,
  isAuthenticated: false,
  isBootstrapping: false,
  authChecked: false,

  setSession: (payload: AuthSessionResponseDTO) => {
    const prev = get();
    const tenantChanged =
      (prev.workspaceId !== null && prev.workspaceId !== payload.workspace.id) ||
      (prev.userId !== null && prev.userId !== payload.user.id);

    set({
      accessToken: payload.access_token,
      userId: payload.user.id,
      email: payload.user.email,
      displayName: payload.user.display_name,
      shareTestingData: Boolean(payload.user.share_testing_data),
      privacyNoticeAcknowledged:
        payload.user.privacy_notice_acknowledged !== undefined
          ? Boolean(payload.user.privacy_notice_acknowledged)
          : true,
      privacyNoticeAcknowledgedAt: payload.user.privacy_notice_acknowledged_at ?? null,
      workspaceId: payload.workspace.id,
      workspaceName: payload.workspace.name,
      orgId: payload.workspace.org_id,
      role: payload.workspace.role,
      isAuthenticated: true,
      authChecked: true,
      isBootstrapping: false,
    });

    if (tenantChanged) {
      clearSessionScopedCaches();
    }
  },

  setAuth: (token, user, workspace) => {
    const prev = get();
    const nextUserId = user?.userId ?? user?.id ?? prev.userId;
    const nextWorkspaceId = workspace?.workspaceId ?? workspace?.id ?? prev.workspaceId;
    const tenantChanged =
      (prev.workspaceId !== null &&
        nextWorkspaceId !== null &&
        prev.workspaceId !== nextWorkspaceId) ||
      (prev.userId !== null && nextUserId !== null && prev.userId !== nextUserId);

    set((state) => ({
      accessToken: token,
      isAuthenticated: Boolean(token),
      authChecked: true,
      isBootstrapping: false,
      userId: user?.userId ?? user?.id ?? state.userId,
      email: user?.email ?? state.email,
      displayName: user?.displayName ?? user?.display_name ?? user?.name ?? state.displayName,
      workspaceId: workspace?.workspaceId ?? workspace?.id ?? state.workspaceId,
      workspaceName: workspace?.workspaceName ?? workspace?.name ?? state.workspaceName,
      orgId: workspace?.orgId ?? workspace?.org_id ?? state.orgId,
      role: workspace?.role ?? state.role,
    }));

    if (tenantChanged) {
      clearSessionScopedCaches();
    }
  },

  setUserProfileState: (profile: UserProfileStateUpdate) => {
    set((state) => ({
      displayName: profile.displayName !== undefined ? profile.displayName : state.displayName,
      shareTestingData:
        profile.shareTestingData !== undefined ? profile.shareTestingData : state.shareTestingData,
      privacyNoticeAcknowledged:
        profile.privacyNoticeAcknowledged !== undefined
          ? profile.privacyNoticeAcknowledged
          : state.privacyNoticeAcknowledged,
      privacyNoticeAcknowledgedAt:
        profile.privacyNoticeAcknowledgedAt !== undefined
          ? profile.privacyNoticeAcknowledgedAt
          : state.privacyNoticeAcknowledgedAt,
    }));
  },

  clearAuth: () => {
    set({
      accessToken: null,
      userId: null,
      email: null,
      displayName: null,
      shareTestingData: false,
      privacyNoticeAcknowledged: true,
      privacyNoticeAcknowledgedAt: null,
      workspaceId: null,
      workspaceName: null,
      orgId: null,
      role: null,
      isAuthenticated: false,
      isBootstrapping: false,
      authChecked: true,
    });
    clearSessionScopedCaches();
  },

  setBootstrapping: (val: boolean) => {
    set({ isBootstrapping: val });
  },

  setAuthChecked: (val: boolean) => {
    set({ authChecked: val });
  },

  updateAccessToken: (token: string | null) => {
    set({
      accessToken: token,
      isAuthenticated: Boolean(token),
    });
  },

  setSessionId: (sessionId: string) => {
    if (typeof window !== 'undefined') {
      try {
        window.sessionStorage.setItem('wikime_session_id', sessionId);
      } catch {
        // Ignored
      }
    }
    set({ sessionId });
  },
}));

export const authStore = {
  getState: useAuthStore.getState,
  setState: useAuthStore.setState,
  subscribe: useAuthStore.subscribe,
  setSession: (payload: AuthSessionResponseDTO) => useAuthStore.getState().setSession(payload),
  setAuth: (token: string, user?: Partial<UserProfile>, workspace?: Partial<WorkspaceContext>) =>
    useAuthStore.getState().setAuth(token, user, workspace),
  setUserProfileState: (profile: UserProfileStateUpdate) =>
    useAuthStore.getState().setUserProfileState(profile),
  clearAuth: () => useAuthStore.getState().clearAuth(),
  setBootstrapping: (val: boolean) => useAuthStore.getState().setBootstrapping(val),
  setAuthChecked: (val: boolean) => useAuthStore.getState().setAuthChecked(val),
  updateAccessToken: (token: string | null) => useAuthStore.getState().updateAccessToken(token),
  setSessionId: (sessionId: string) => useAuthStore.getState().setSessionId(sessionId),
};
