import { API_ENDPOINTS, getIdentityUnlinkUrl, getOAuthLinkStartUrl } from '@/lib/constants';
import type {
  AuthCapabilitiesDTO,
  AuthIdentitiesResponseDTO,
  AuthSessionResponseDTO,
  LoginRequestDTO,
  OAuthExchangeRequestDTO,
  OAuthLinkStartResponseDTO,
  OAuthProviderType,
  SignupChallengeResponseDTO,
  SignupResendRequestDTO,
  SignupStartRequestDTO,
  SignupVerifyRequestDTO,
} from '@/lib/dtos';
import { authStore } from '@/stores/authStore';

export class ApiError extends Error {
  readonly status: number;
  readonly retryAfter?: number;
  readonly code?: string;
  readonly attemptsRemaining?: number;

  constructor(
    status: number,
    message: string,
    retryAfter?: number,
    code?: string,
    attemptsRemaining?: number,
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryAfter = retryAfter;
    this.code = code;
    this.attemptsRemaining = attemptsRemaining;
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
  API_ENDPOINTS.AUTH_SIGNUP_START,
  API_ENDPOINTS.AUTH_SIGNUP_RESEND,
  API_ENDPOINTS.AUTH_SIGNUP_VERIFY,
  API_ENDPOINTS.AUTH_OAUTH_EXCHANGE,
  API_ENDPOINTS.AUTH_CAPABILITIES,
];

export const DEFAULT_AUTH_CAPABILITIES: AuthCapabilitiesDTO = {
  email_signup: { enabled: false },
  oauth: {
    google: { enabled: false },
    github: { enabled: false },
  },
};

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

async function parseApiErrorResponse(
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

  return new ApiError(
    response.status,
    message,
    rawRetryAfter ?? headerRetryAfter,
    code,
    attemptsRemaining,
  );
}

export async function startEmailSignup(
  payload: SignupStartRequestDTO,
): Promise<SignupChallengeResponseDTO> {
  const response = await fetch(API_ENDPOINTS.AUTH_SIGNUP_START, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const fallback =
      response.status === 409
        ? 'An account with this email already exists.'
        : response.status === 429
          ? 'Too many signup attempts. Please wait and try again.'
          : response.status === 503
            ? 'Unable to send verification email right now. Please try again.'
            : `Signup failed with status ${response.status}`;
    throw await parseApiErrorResponse(response, fallback);
  }

  return (await response.json()) as SignupChallengeResponseDTO;
}

export async function resendSignupOtp(email: string): Promise<SignupChallengeResponseDTO> {
  const payload: SignupResendRequestDTO = { email };

  const response = await fetch(API_ENDPOINTS.AUTH_SIGNUP_RESEND, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const fallback =
      response.status === 429
        ? 'Please wait before requesting another code.'
        : response.status === 503
          ? 'Unable to send verification email right now. Please try again.'
          : `Failed to resend verification code (status ${response.status})`;
    throw await parseApiErrorResponse(response, fallback);
  }

  return (await response.json()) as SignupChallengeResponseDTO;
}

export async function verifySignupOtp(
  email: string,
  code: string,
): Promise<AuthSessionResponseDTO> {
  const payload: SignupVerifyRequestDTO = { email, code };

  const response = await fetch(API_ENDPOINTS.AUTH_SIGNUP_VERIFY, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const fallback =
      response.status === 400 || response.status === 401
        ? 'Invalid verification code.'
        : response.status === 409
          ? 'An account with this email already exists.'
          : response.status === 410
            ? 'Verification code has expired. Please request a new code.'
            : response.status === 423 || response.status === 429
              ? 'Too many verification attempts. Please request a new code.'
              : `Verification failed with status ${response.status}`;
    throw await parseApiErrorResponse(response, fallback);
  }

  const data = (await response.json()) as AuthSessionResponseDTO;
  authStore.setSession(data);
  return data;
}

export async function exchangeOAuthCode(code: string): Promise<AuthSessionResponseDTO> {
  const payload: OAuthExchangeRequestDTO = { code };

  const response = await fetch(API_ENDPOINTS.AUTH_OAUTH_EXCHANGE, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(
      response,
      'This sign-in session expired or is no longer valid. Please try again.',
    );
  }

  const data = (await response.json()) as AuthSessionResponseDTO;
  authStore.setSession(data);
  return data;
}

export async function fetchConnectedIdentities(): Promise<AuthIdentitiesResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.AUTH_IDENTITIES);

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load connected accounts.');
  }

  return (await response.json()) as AuthIdentitiesResponseDTO;
}

export async function startOAuthProviderLink(
  provider: OAuthProviderType,
): Promise<OAuthLinkStartResponseDTO> {
  const response = await apiFetch(getOAuthLinkStartUrl(provider), {
    method: 'POST',
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to start account connection.');
  }

  return (await response.json()) as OAuthLinkStartResponseDTO;
}

export async function unlinkOAuthProvider(
  provider: OAuthProviderType,
): Promise<AuthIdentitiesResponseDTO> {
  const response = await apiFetch(getIdentityUnlinkUrl(provider), {
    method: 'DELETE',
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to disconnect account.');
  }

  return (await response.json()) as AuthIdentitiesResponseDTO;
}

/**
 * Fetches nonsecret public auth capability flags for login/signup UI gating.
 * Falls back to enabled defaults on local/network errors so dev and mocked test
 * environments remain usable without requiring provider configuration.
 */
export async function fetchAuthCapabilities(): Promise<AuthCapabilitiesDTO> {
  try {
    const response = await fetch(API_ENDPOINTS.AUTH_CAPABILITIES, {
      method: 'GET',
      credentials: 'include',
    });

    if (!response || !response.ok) {
      return DEFAULT_AUTH_CAPABILITIES;
    }

    const data = (await response.json()) as Partial<AuthCapabilitiesDTO> | null;
    if (!data || typeof data !== 'object') {
      return DEFAULT_AUTH_CAPABILITIES;
    }

    return {
      email_signup: {
        enabled:
          typeof data.email_signup?.enabled === 'boolean' ? data.email_signup.enabled : false,
      },
      oauth: {
        google: {
          enabled:
            typeof data.oauth?.google?.enabled === 'boolean' ? data.oauth.google.enabled : false,
        },
        github: {
          enabled:
            typeof data.oauth?.github?.enabled === 'boolean' ? data.oauth.github.enabled : false,
        },
      },
    };
  } catch {
    return DEFAULT_AUTH_CAPABILITIES;
  }
}
