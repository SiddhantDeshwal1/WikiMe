import { create } from 'zustand';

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
  displayName?: string;
  name?: string;
}

export interface WorkspaceContext {
  workspaceId?: string;
  id?: string;
  orgId?: string;
}

export interface AuthState {
  accessToken: string | null;
  sessionId: string;
  userId: string;
  displayName: string;
  workspaceId: string;
  orgId: string;
  isAuthenticated: boolean;

  setAuth: (
    token: string,
    user?: Partial<UserProfile>,
    workspace?: Partial<WorkspaceContext>
  ) => void;
  clearAuth: () => void;
  updateAccessToken: (token: string | null) => void;
  setSessionId: (sessionId: string) => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  accessToken: null,
  sessionId: getInitialSessionId(),
  userId: 'usr_man37',
  displayName: 'Man37',
  workspaceId: 'ws_default',
  orgId: 'org_default',
  isAuthenticated: false,

  setAuth: (token, user, workspace) => {
    set((state) => ({
      accessToken: token,
      isAuthenticated: true,
      userId: user?.userId ?? user?.id ?? state.userId,
      displayName: user?.displayName ?? user?.name ?? state.displayName,
      workspaceId: workspace?.workspaceId ?? workspace?.id ?? state.workspaceId,
      orgId: workspace?.orgId ?? state.orgId,
    }));
  },

  clearAuth: () => {
    set({
      accessToken: null,
      isAuthenticated: false,
    });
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
  setAuth: (
    token: string,
    user?: Partial<UserProfile>,
    workspace?: Partial<WorkspaceContext>
  ) => useAuthStore.getState().setAuth(token, user, workspace),
  clearAuth: () => useAuthStore.getState().clearAuth(),
};
