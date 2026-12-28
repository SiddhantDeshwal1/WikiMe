import type { QueryClient } from '@tanstack/react-query';
import { API_ENDPOINTS } from '@/lib/constants';
import type { AuthSessionResponseDTO, IngestDraftDTO } from '@/lib/dtos';
import { toast } from 'sonner';
import {
  authStore,
  clearSessionScopedCaches,
  registerSessionCacheClearer,
} from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';

export const AUTH_EXPIRED_MESSAGE =
  'Your session expired. Please sign in again to resend your message.';

export class ApiError extends Error {
  readonly status: number;
  readonly retryAfter?: number;
  readonly code?: string;
  readonly attemptsRemaining?: number;
  readonly latestDraft?: IngestDraftDTO | null;

  constructor(
    status: number,
    message: string,
    retryAfter?: number,
    code?: string,
    attemptsRemaining?: number,
    latestDraft?: IngestDraftDTO | null,
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
    this.code = code;
    this.attemptsRemaining = attemptsRemaining;
    this.latestDraft = latestDraft;
    Object.setPrototypeOf(this, ApiError.prototype);
  }
}

export type ApiFetchInit = RequestInit & {
  skipAuthRefresh?: boolean;
};

export interface MutationRequestOptions {
  idempotencyKey?: string;
  signal?: AbortSignal;
}

const AUTH_NO_REFRESH_PATHS: readonly string[] = [
  API_ENDPOINTS.AUTH_LOGIN,
  API_ENDPOINTS.AUTH_REFRESH,
  API_ENDPOINTS.AUTH_LOGOUT,
  API_ENDPOINTS.AUTH_SIGNUP_START,
  API_ENDPOINTS.AUTH_SIGNUP_RESEND,
  API_ENDPOINTS.AUTH_SIGNUP_VERIFY,
  API_ENDPOINTS.AUTH_OAUTH_EXCHANGE,
  API_ENDPOINTS.AUTH_CAPABILITIES,
];

let inFlightRefresh: Promise<AuthSessionResponseDTO | null> | null = null;
let registeredQueryClient: QueryClient | null = null;
let unregisterQueryClearer: (() => void) | null = null;

export function registerQueryClient(client: QueryClient | null): void {
  if (unregisterQueryClearer) {
    unregisterQueryClearer();
    unregisterQueryClearer = null;
  }

  registeredQueryClient = client;

  if (client) {
    unregisterQueryClearer = registerSessionCacheClearer(() => {
      client.clear();
    });
  }
}

export function getRegisteredQueryClient(): QueryClient | null {
  return registeredQueryClient;
}

export function clearWorkspaceAndSessionCaches(): void {
  clearSessionScopedCaches();
  registeredQueryClient?.clear();
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `idem_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

export function withIdempotencyHeaders(
  baseHeaders?: HeadersInit,
  idempotencyKey?: string,
): Headers {
  const headers = new Headers(baseHeaders);
  if (!headers.has('Idempotency-Key')) {
    headers.set('Idempotency-Key', idempotencyKey ?? generateIdempotencyKey());
  }
  return headers;
}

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

export function parseRetryAfterHeader(value: string | null): number | undefined {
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

function captureUnacceptedDraft(): string | null {
  const state = useChatStore.getState();
  for (let i = state.messages.length - 1; i >= 0; i -= 1) {
    const msg = state.messages[i];
    if (msg.role === 'user' && msg.delivery_state === 'submitting' && msg.content.trim()) {
      return msg.content;
    }
  }
  return state.restoredDraft;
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
    const pendingDraft = captureUnacceptedDraft();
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
    const chatStore = useChatStore.getState();
    if (pendingDraft) {
      chatStore.setRestoredDraft(pendingDraft);
    }
    chatStore.setAuthExpiredMessage(AUTH_EXPIRED_MESSAGE);
    toast.error(AUTH_EXPIRED_MESSAGE);
  }

  return response;
}

export async function parseApiErrorResponse(
  response: Response,
  fallbackMessage: string,
): Promise<ApiError> {
  let body: Record<string, unknown> | null = null;
  try {
    const parsed: unknown = await response.json();
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      body = parsed as Record<string, unknown>;
    }
  } catch {
    body = null;
  }

  const detailObj =
    body?.detail && typeof body.detail === 'object' && !Array.isArray(body.detail)
      ? (body.detail as Record<string, unknown>)
      : null;

  const firstValidationMsg =
    Array.isArray(body?.detail) &&
    body.detail.length > 0 &&
    body.detail[0] &&
    typeof body.detail[0] === 'object' &&
    typeof (body.detail[0] as { msg?: unknown }).msg === 'string'
      ? (body.detail[0] as { msg: string }).msg
      : undefined;

  const code =
    (typeof detailObj?.code === 'string' && detailObj.code) ||
    (typeof body?.code === 'string' && body.code) ||
    (typeof detailObj?.error_code === 'string' && detailObj.error_code) ||
    (typeof body?.error_code === 'string' && body.error_code) ||
    undefined;

  const message =
    (typeof detailObj?.message === 'string' && detailObj.message) ||
    (typeof body?.detail === 'string' && body.detail) ||
    (typeof body?.message === 'string' && body.message) ||
    firstValidationMsg ||
    fallbackMessage;

  const rawRetryAfter =
    typeof detailObj?.retry_after === 'number' && Number.isFinite(detailObj.retry_after)
      ? detailObj.retry_after
      : typeof body?.retry_after === 'number' && Number.isFinite(body.retry_after)
        ? body.retry_after
        : undefined;

  const headerRetryAfter = parseRetryAfterHeader(
    typeof response.headers?.get === 'function' ? response.headers.get('Retry-After') : null,
  );

  const attemptsRemaining =
    typeof detailObj?.attempts_remaining === 'number' &&
    Number.isFinite(detailObj.attempts_remaining)
      ? detailObj.attempts_remaining
      : typeof body?.attempts_remaining === 'number' && Number.isFinite(body.attempts_remaining)
        ? body.attempts_remaining
        : undefined;

  const rawLatestDraft = detailObj?.latest_draft ?? body?.latest_draft;
  const latestDraft =
    rawLatestDraft && typeof rawLatestDraft === 'object' && !Array.isArray(rawLatestDraft)
      ? (rawLatestDraft as IngestDraftDTO)
      : undefined;

  return new ApiError(
    response.status,
    message,
    rawRetryAfter ?? headerRetryAfter,
    code,
    attemptsRemaining,
    latestDraft,
  );
}
