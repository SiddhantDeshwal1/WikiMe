import { API_ENDPOINTS } from '@/lib/constants';
import type { AuthSessionResponseDTO, LoginRequestDTO } from '@/lib/dtos';
import { authStore } from '@/stores/authStore';

export class ApiError extends Error {
  readonly status: number;
  readonly retryAfter?: number;

  constructor(status: number, message: string, retryAfter?: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
    Object.setPrototypeOf(this, ApiError.prototype);
  }
}

export type ApiFetchInit = RequestInit & {
  skipAuthRefresh?: boolean;
};

const AUTH_NO_REFRESH_PATHS: readonly string[] = [
  API_ENDPOINTS.AUTH_LOGIN,
  API_ENDPOINTS.AUTH_REFRESH,
  API_ENDPOINTS.AUTH_LOGOUT,
];

let inFlightRefresh: Promise<AuthSessionResponseDTO | null> | null = null;

function getPathname(input: string): string {
  try {
    return new URL(input, 'http://localhost').pathname;
  } catch {
    return input.split('?')[0].split('#')[0];
  }
}

function isNoRefreshAuthPath(input: string): boolean {
  const pathname = getPathname(input);
  return AUTH_NO_REFRESH_PATHS.some((path) => pathname === path);
}

function buildAuthHeaders(baseHeaders?: HeadersInit, overrideAccessToken?: string | null): Headers {
  const headers = new Headers(baseHeaders);
  const state = authStore.getState();
  const token = overrideAccessToken !== undefined ? overrideAccessToken : state.accessToken;

  if (token && (overrideAccessToken !== undefined || !headers.has('Authorization'))) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  if (state.workspaceId && !headers.has('X-Workspace-Id')) {
    headers.set('X-Workspace-Id', state.workspaceId);
  }
  if (state.orgId && !headers.has('X-Org-Id')) {
    headers.set('X-Org-Id', state.orgId);
  }

  return headers;
}

function parseRetryAfterHeader(value: string | null): number | undefined {
  if (!value) return undefined;
  const trimmed = value.trim();
  if (!trimmed) return undefined;

  if (/^\d+(\.\d+)?$/.test(trimmed)) {
    const seconds = Number(trimmed);
    return Number.isFinite(seconds) ? seconds : undefined;
  }

  const parsedDateMs = Date.parse(trimmed);
  if (!Number.isNaN(parsedDateMs)) {
    return Math.max(0, Math.ceil((parsedDateMs - Date.now()) / 1000));
  }

  return undefined;
}

/**
 * Single-flight session refresh using the HttpOnly refresh cookie.
 * Deduplicates concurrent callers onto a single in-flight request.
 */
export async function refreshSession(): Promise<AuthSessionResponseDTO | null> {
  if (inFlightRefresh) {
    return inFlightRefresh;
  }

  inFlightRefresh = (async (): Promise<AuthSessionResponseDTO | null> => {
    try {
      const response = await fetch(API_ENDPOINTS.AUTH_REFRESH, {
        method: 'POST',
        credentials: 'include',
      });

      if (!response.ok) {
        authStore.clearAuth();
        return null;
      }

      const data = (await response.json()) as AuthSessionResponseDTO;
      if (!data || typeof data.access_token !== 'string' || !data.user || !data.workspace) {
        authStore.clearAuth();
        return null;
      }

      authStore.setSession(data);
      return data;
    } catch {
      authStore.clearAuth();
      return null;
    } finally {
      inFlightRefresh = null;
    }
  })();

  return inFlightRefresh;
}

export async function refreshAccessToken(): Promise<string | null> {
  const session = await refreshSession();
  return session?.access_token ?? null;
}

/**
 * Authenticated fetch wrapper that always includes HttpOnly cookies,
 * injects Bearer token and tenant headers from authStore, and performs
 * a single-flight refresh + single retry on HTTP 401.
 */
export async function apiFetch(input: string, init: ApiFetchInit = {}): Promise<Response> {
  const { skipAuthRefresh = false, headers: initHeaders, ...restInit } = init;

  const headers = buildAuthHeaders(initHeaders);
  const response = await fetch(input, {
    ...restInit,
    headers,
    credentials: 'include',
  });

  if (response.status === 401 && !skipAuthRefresh && !isNoRefreshAuthPath(input)) {
    const refreshedToken = await refreshAccessToken();
    if (refreshedToken) {
      const retryHeaders = buildAuthHeaders(initHeaders, refreshedToken);
      return fetch(input, {
        ...restInit,
        headers: retryHeaders,
        credentials: 'include',
      });
    }

    authStore.clearAuth();
  }

  return response;
}

export async function loginWithPassword(
  email: string,
  password: string,
): Promise<AuthSessionResponseDTO> {
  const payload: LoginRequestDTO = { email, password };

  const response = await fetch(API_ENDPOINTS.AUTH_LOGIN, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    let body: { detail?: unknown; message?: unknown; retry_after?: unknown } | null = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }

    const message =
      (typeof body?.detail === 'string' && body.detail) ||
      (typeof body?.message === 'string' && body.message) ||
      (response.status === 401
        ? 'Invalid email or password.'
        : response.status === 429
          ? 'Too many login attempts. Please wait and try again.'
          : `Login failed with status ${response.status}`);

    const jsonRetryAfter =
      typeof body?.retry_after === 'number' && Number.isFinite(body.retry_after)
        ? body.retry_after
        : undefined;
    const headerRetryAfter = parseRetryAfterHeader(response.headers.get('Retry-After'));

    throw new ApiError(response.status, message, jsonRetryAfter ?? headerRetryAfter);
  }

  const data = (await response.json()) as AuthSessionResponseDTO;
  authStore.setSession(data);
  return data;
}

export async function logoutSession(): Promise<void> {
  try {
    const token = authStore.getState().accessToken;
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};

    await fetch(API_ENDPOINTS.AUTH_LOGOUT, {
      method: 'POST',
      credentials: 'include',
      headers,
    });
  } catch {
    // Ignore network failures during logout so local state is always cleared.
  } finally {
    authStore.clearAuth();
  }
}
