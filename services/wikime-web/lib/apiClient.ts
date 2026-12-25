import type { QueryClient } from '@tanstack/react-query';
import {
  API_ENDPOINTS,
  INGEST_LIMITS,
  MODEL_PROFILES,
  getIdentityUnlinkUrl,
  getOAuthLinkStartUrl,
} from '@/lib/constants';
import type {
  AudioTranscriptionResponseDTO,
  AuthCapabilitiesDTO,
  AuthIdentitiesResponseDTO,
  AuthMeResponseDTO,
  AuthSessionResponseDTO,
  ChatCapabilitiesDTO,
  ConfirmIngestPayloadDTO,
  ConflictListResponseDTO,
  ConflictRecordDTO,
  ConflictResolveRequestDTO,
  ConflictResolveResponseDTO,
  ConversationDTO,
  ConversationDetailDTO,
  DeadReportDTO,
  DeleteMemoryResponseDTO,
  DiscardIngestPayloadDTO,
  DiscardIngestResponseDTO,
  EffortLevel,
  EvidenceInspectionDTO,
  IngestAssertionListResponseDTO,
  IngestCorrectionPayloadDTO,
  IngestCorrectionResponseDTO,
  IngestDraftDTO,
  IngestListResponseDTO,
  IngestSubmitResponseDTO,
  IngestBatchSubmitResponseDTO,
  LoginRequestDTO,
  MemoryCorrectionPayloadDTO,
  MemoryCorrectionResponseDTO,
  MemoryDetailDTO,
  MemoryListResponseDTO,
  ModelProfileId,
  OAuthExchangeRequestDTO,
  OAuthLinkStartResponseDTO,
  OAuthProviderType,
  PatchIngestPayloadDTO,
  ResolveDeadReportPayloadDTO,
  SearchResponseDTO,
  SignupChallengeResponseDTO,
  SignupResendRequestDTO,
  SignupStartRequestDTO,
  SignupVerifyRequestDTO,
  TokenUsageResponseDTO,
  UnitDecisionPayloadDTO,
  UnitDecisionResponseDTO,
  UnitListResponseDTO,
  UpdateUserPreferencesRequestDTO,
} from '@/lib/dtos';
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

export const DEFAULT_AUTH_CAPABILITIES: AuthCapabilitiesDTO = {
  email_signup: { enabled: false },
  oauth: {
    google: { enabled: false },
    github: { enabled: false },
  },
};

export const DEFAULT_CHAT_CAPABILITIES: ChatCapabilitiesDTO = {
  models: [
    {
      id: 'everyday',
      label: MODEL_PROFILES.everyday.label,
      enabled: true,
      default_effort: 'low',
      supported_efforts: ['low', 'medium', 'high'],
    },
    {
      id: 'reasoning',
      label: MODEL_PROFILES.reasoning.label,
      enabled: true,
      default_effort: 'high',
      supported_efforts: ['low', 'medium', 'high'],
    },
  ],
  default_model_profile: 'everyday',
  default_effort: 'low',
  upload: {
    max_files: INGEST_LIMITS.MAX_FILES,
    max_file_bytes: INGEST_LIMITS.MAX_FILE_BYTES,
    max_total_bytes: INGEST_LIMITS.MAX_TOTAL_BYTES,
    accepted_extensions: [...INGEST_LIMITS.ACCEPTED_EXTENSIONS],
    accepted_filenames: [...INGEST_LIMITS.ACCEPTED_FILENAMES],
  },
};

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

function withIdempotencyHeaders(baseHeaders?: HeadersInit, idempotencyKey?: string): Headers {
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

function syncAuthUserPreferences(user: AuthMeResponseDTO['user']): void {
  authStore.setUserProfileState({
    displayName: user.display_name,
    shareTestingData:
      user.share_testing_data !== undefined ? Boolean(user.share_testing_data) : undefined,
    privacyNoticeAcknowledged:
      user.privacy_notice_acknowledged !== undefined
        ? Boolean(user.privacy_notice_acknowledged)
        : undefined,
    privacyNoticeAcknowledgedAt:
      user.privacy_notice_acknowledged_at !== undefined
        ? user.privacy_notice_acknowledged_at
        : undefined,
    preferredModelProfile: user.preferred_model_profile,
    preferredEffortEveryday: user.preferred_effort_everyday,
    preferredEffortReasoning: user.preferred_effort_reasoning,
  });
}

export async function fetchAuthMe(signal?: AbortSignal): Promise<AuthMeResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.AUTH_ME, {
    method: 'GET',
    signal,
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load current user profile.');
  }

  const data = (await response.json()) as AuthMeResponseDTO;
  if (data?.user) {
    syncAuthUserPreferences(data.user);
  }
  return data;
}

export async function updateUserPreferences(
  payload: UpdateUserPreferencesRequestDTO,
): Promise<AuthMeResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.AUTH_PREFERENCES, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to update user preferences.');
  }

  const data = (await response.json()) as AuthMeResponseDTO;
  if (data?.user) {
    syncAuthUserPreferences(data.user);
  }
  return data;
}

export async function getChatCapabilities(signal?: AbortSignal): Promise<ChatCapabilitiesDTO> {
  try {
    const response = await apiFetch(API_ENDPOINTS.CHAT_CAPABILITIES, {
      method: 'GET',
      signal,
    });
    if (!response || !response.ok) {
      return DEFAULT_CHAT_CAPABILITIES;
    }
    const raw = (await response.json()) as Partial<ChatCapabilitiesDTO> | null;
    if (!raw || typeof raw !== 'object') {
      return DEFAULT_CHAT_CAPABILITIES;
    }
    const rawModels = Array.isArray(raw.models) ? raw.models : [];
    const normalizedModels = DEFAULT_CHAT_CAPABILITIES.models.map((fallback) => {
      const matched = rawModels.find((m) => m && m.id === fallback.id);
      if (!matched) return fallback;
      const supported = Array.isArray(matched.supported_efforts)
        ? matched.supported_efforts.filter(
            (e): e is EffortLevel => e === 'low' || e === 'medium' || e === 'high',
          )
        : fallback.supported_efforts;
      return {
        id: fallback.id,
        label:
          typeof matched.label === 'string' && matched.label.trim()
            ? matched.label.trim()
            : fallback.label,
        enabled: typeof matched.enabled === 'boolean' ? matched.enabled : fallback.enabled,
        default_effort:
          matched.default_effort === 'low' ||
          matched.default_effort === 'medium' ||
          matched.default_effort === 'high'
            ? matched.default_effort
            : fallback.default_effort,
        supported_efforts: supported.length > 0 ? supported : fallback.supported_efforts,
        unavailable_reason: matched.unavailable_reason ?? null,
      };
    });
    const defaultProfile: ModelProfileId =
      raw.default_model_profile === 'reasoning' ? 'reasoning' : 'everyday';
    const defaultEffort: EffortLevel =
      raw.default_effort === 'low' ||
      raw.default_effort === 'medium' ||
      raw.default_effort === 'high'
        ? raw.default_effort
        : 'low';
    return {
      models: normalizedModels,
      default_model_profile: defaultProfile,
      default_effort: defaultEffort,
      upload: {
        max_files:
          typeof raw.upload?.max_files === 'number'
            ? raw.upload.max_files
            : DEFAULT_CHAT_CAPABILITIES.upload.max_files,
        max_file_bytes:
          typeof raw.upload?.max_file_bytes === 'number'
            ? raw.upload.max_file_bytes
            : DEFAULT_CHAT_CAPABILITIES.upload.max_file_bytes,
        max_total_bytes:
          typeof raw.upload?.max_total_bytes === 'number'
            ? raw.upload.max_total_bytes
            : DEFAULT_CHAT_CAPABILITIES.upload.max_total_bytes,
        accepted_extensions: Array.isArray(raw.upload?.accepted_extensions)
          ? raw.upload.accepted_extensions
          : DEFAULT_CHAT_CAPABILITIES.upload.accepted_extensions,
        accepted_filenames: Array.isArray(raw.upload?.accepted_filenames)
          ? raw.upload.accepted_filenames
          : DEFAULT_CHAT_CAPABILITIES.upload.accepted_filenames,
      },
    };
  } catch {
    return DEFAULT_CHAT_CAPABILITIES;
  }
}

export async function fetchTokenUsage(
  days: number = 365,
  signal?: AbortSignal,
): Promise<TokenUsageResponseDTO> {
  const response = await apiFetch(
    `${API_ENDPOINTS.USAGE_TOKENS}?days=${encodeURIComponent(String(days))}`,
    {
      method: 'GET',
      signal,
    },
  );

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load token usage.');
  }

  return (await response.json()) as TokenUsageResponseDTO;
}

/**
 * Fetches nonsecret public auth capability flags for login/signup UI gating.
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

// ---------------------------------------------------------------------------
// Knowledge Ingestion, Memories, Search, Conflicts, Conversations & Triage
// ---------------------------------------------------------------------------

export async function submitIngest(
  input: {
    text?: string;
    files?: File[];
    conversationId?: string | null;
    chatOrigin?: boolean;
    asJson?: boolean;
  },
  options?: MutationRequestOptions,
): Promise<IngestBatchSubmitResponseDTO> {
  const trimmedText = input.text?.trim() ?? '';
  const hasFiles = (input.files?.length ?? 0) > 0;
  const idempotencyKey = options?.idempotencyKey ?? crypto.randomUUID();

  let response: Response;
  if (input.asJson && !hasFiles) {
    const jsonBody: Record<string, unknown> = {};
    if (trimmedText) jsonBody.text = trimmedText;
    if (input.conversationId) jsonBody.conversation_id = input.conversationId;
    if (input.chatOrigin !== undefined) jsonBody.chat_origin = input.chatOrigin;
    jsonBody.multi_source_batch = true;

    response = await apiFetch(API_ENDPOINTS.INGEST, {
      method: 'POST',
      headers: withIdempotencyHeaders({ 'Content-Type': 'application/json' }, idempotencyKey),
      body: JSON.stringify(jsonBody),
      signal: options?.signal,
    });
  } else {
    const formData = new FormData();
    if (trimmedText) {
      formData.append('text', trimmedText);
    }
    for (const file of input.files ?? []) {
      formData.append('files', file);
    }
    if (input.conversationId) {
      formData.append('conversation_id', input.conversationId);
    }
    if (input.chatOrigin !== undefined) {
      formData.append('chat_origin', input.chatOrigin ? 'true' : 'false');
    }
    formData.append('multi_source_batch', 'true');
    formData.append('allow_partial', 'true');

    response = await apiFetch(API_ENDPOINTS.INGEST, {
      method: 'POST',
      headers: withIdempotencyHeaders(undefined, idempotencyKey),
      body: formData,
      signal: options?.signal,
    });
  }

  if (!response.ok || response.status !== 202) {
    throw await parseApiErrorResponse(response, `Upload failed with status ${response.status}.`);
  }

  const payload = (await response.json()) as IngestBatchSubmitResponseDTO | IngestSubmitResponseDTO;
  if ('items' in payload) {
    if (!Array.isArray(payload.items)) {
      throw new Error('Upload returned an invalid batch response.');
    }
    return payload;
  }
  return {
    batch_id: payload.batch_id ?? null,
    items: [payload],
    rejected_files: payload.rejected_files ?? [],
  };
}

export async function listIngests(
  status: 'active' | 'failed' | 'all' = 'active',
  opts?: AbortSignal | { signal?: AbortSignal; conversationId?: string | null },
): Promise<IngestDraftDTO[]> {
  const signal = opts && 'aborted' in opts ? opts : opts?.signal;
  const conversationId = opts && !('aborted' in opts) ? opts.conversationId : undefined;
  const qs = new URLSearchParams({ status });
  if (conversationId) {
    qs.set('conversation_id', conversationId);
  }
  const url = `${API_ENDPOINTS.INGEST}?${qs.toString()}`;
  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load pending uploads.');
  }
  const data = (await response.json()) as IngestListResponseDTO | IngestDraftDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  return Array.isArray(data?.items) ? data.items : [];
}

export async function getIngest(ingestId: string, signal?: AbortSignal): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DETAIL(ingestId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to fetch upload status.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function listIngestAssertions(
  ingestId: string,
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<IngestAssertionListResponseDTO> {
  const qs = new URLSearchParams();
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const baseUrl = API_ENDPOINTS.INGEST_ASSERTIONS(ingestId);
  const url = query ? `${baseUrl}?${query}` : baseUrl;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load extracted assertions.');
  }
  return (await response.json()) as IngestAssertionListResponseDTO;
}

export async function listIngestUnits(
  ingestId: string,
  params?: { publication_state?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<UnitListResponseDTO> {
  const qs = new URLSearchParams();
  if (params?.publication_state) qs.set('publication_state', params.publication_state);
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const baseUrl = `${API_ENDPOINTS.INGEST_DETAIL(ingestId)}/units`;
  const url = query ? `${baseUrl}?${query}` : baseUrl;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load extracted knowledge units.');
  }
  return (await response.json()) as UnitListResponseDTO;
}

export async function decideIngestUnit(
  ingestId: string,
  unitId: string,
  payload: UnitDecisionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<UnitDecisionResponseDTO> {
  const url = `${API_ENDPOINTS.INGEST_DETAIL(ingestId)}/units/${encodeURIComponent(unitId)}/decision`;
  const response = await apiFetch(url, {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to save review decision.');
  }
  return (await response.json()) as UnitDecisionResponseDTO;
}

export async function submitIngestCorrection(
  ingestId: string,
  payload: IngestCorrectionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestCorrectionResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_CORRECTIONS(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to submit factual correction.');
  }
  return (await response.json()) as IngestCorrectionResponseDTO;
}

export async function patchIngest(
  ingestId: string,
  payload: PatchIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DETAIL(ingestId), {
    method: 'PATCH',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to update draft metadata.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function confirmIngest(
  ingestId: string,
  payload: ConfirmIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_CONFIRM(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to confirm and index draft.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function discardIngest(
  ingestId: string,
  payload?: DiscardIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<DiscardIngestResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DISCARD(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload ?? {}),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to discard draft.');
  }
  return (await response.json()) as DiscardIngestResponseDTO;
}

export async function retryIngest(
  ingestId: string,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_RETRY(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to retry upload.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function listMemories(
  params?: { q?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<MemoryListResponseDTO> {
  const qs = new URLSearchParams();
  if (params?.q) qs.set('q', params.q);
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const url = query ? `${API_ENDPOINTS.MEMORIES}?${query}` : API_ENDPOINTS.MEMORIES;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load saved memories.');
  }
  return (await response.json()) as MemoryListResponseDTO;
}

export async function getMemory(itemId: string, signal?: AbortSignal): Promise<MemoryDetailDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_DETAIL(itemId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load memory details.');
  }
  return (await response.json()) as MemoryDetailDTO;
}

export async function getMemoryEvidence(
  itemId: string,
  evidenceId: string,
  options?: {
    versionId?: string | null;
    sourceRevisionId?: string | null;
    signal?: AbortSignal;
  },
): Promise<EvidenceInspectionDTO> {
  const url = API_ENDPOINTS.MEMORY_EVIDENCE(itemId, evidenceId, {
    versionId: options?.versionId,
    sourceRevisionId: options?.sourceRevisionId,
  });
  const response = await apiFetch(url, {
    method: 'GET',
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(
      response,
      response.status === 404
        ? 'Source evidence is unavailable or deleted.'
        : 'Unable to load source evidence.',
    );
  }
  return (await response.json()) as EvidenceInspectionDTO;
}

export async function deleteMemory(
  itemId: string,
  options?: MutationRequestOptions,
): Promise<DeleteMemoryResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_DETAIL(itemId), {
    method: 'DELETE',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to delete memory.');
  }
  return (await response.json()) as DeleteMemoryResponseDTO;
}

export async function submitMemoryCorrection(
  itemId: string,
  payload: MemoryCorrectionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<MemoryCorrectionResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_CORRECTIONS(itemId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to submit memory correction.');
  }
  return (await response.json()) as MemoryCorrectionResponseDTO;
}

export async function searchKnowledge(
  params: { q: string; category?: 'all' | 'memories' | 'chats'; limit?: number },
  signal?: AbortSignal,
): Promise<SearchResponseDTO> {
  const qs = new URLSearchParams();
  qs.set('q', params.q);
  if (params.category) qs.set('category', params.category);
  if (typeof params.limit === 'number') qs.set('limit', String(params.limit));

  const response = await apiFetch(`${API_ENDPOINTS.SEARCH}?${qs.toString()}`, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Search failed.');
  }
  return (await response.json()) as SearchResponseDTO;
}

export async function listConflicts(signal?: AbortSignal): Promise<ConflictRecordDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.CONFLICTS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conflicts.');
  }
  const data = (await response.json()) as ConflictListResponseDTO | ConflictRecordDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  return Array.isArray(data?.conflicts) ? data.conflicts : [];
}

export async function resolveConflict(
  conflictId: string,
  payload: ConflictResolveRequestDTO,
  options?: MutationRequestOptions,
): Promise<ConflictResolveResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.CONFLICT_RESOLVE(conflictId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to resolve conflict.');
  }
  return (await response.json()) as ConflictResolveResponseDTO;
}

export async function listConversations(signal?: AbortSignal): Promise<ConversationDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATIONS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conversations.');
  }
  const data = (await response.json()) as
    { items?: ConversationDTO[]; conversations?: ConversationDTO[] } | ConversationDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  if (Array.isArray(data?.items)) {
    return data.items;
  }
  return Array.isArray(data?.conversations) ? data.conversations : [];
}

export async function getConversation(
  conversationId: string,
  signal?: AbortSignal,
): Promise<ConversationDetailDTO> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATION_DETAIL(conversationId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conversation.');
  }
  return (await response.json()) as ConversationDetailDTO;
}

export async function deleteConversation(
  conversationId: string,
  options?: MutationRequestOptions,
): Promise<{ id?: string; status?: string }> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATION_DETAIL(conversationId), {
    method: 'DELETE',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to delete conversation.');
  }
  return (await response.json()) as { id?: string; status?: string };
}

export async function listDeadReports(signal?: AbortSignal): Promise<DeadReportDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.DEAD_REPORTS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load failed ingestions.');
  }
  const data = (await response.json()) as
    { items?: DeadReportDTO[]; reports?: DeadReportDTO[] } | DeadReportDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  if (Array.isArray(data?.items)) {
    return data.items;
  }
  return Array.isArray(data?.reports) ? data.reports : [];
}

export async function resolveDeadReport(
  reportId: string,
  payload: ResolveDeadReportPayloadDTO,
  options?: MutationRequestOptions,
): Promise<unknown> {
  const response = await apiFetch(
    `${API_ENDPOINTS.DEAD_REPORTS}/${encodeURIComponent(reportId)}/resolve`,
    {
      method: 'POST',
      headers: withIdempotencyHeaders(
        { 'Content-Type': 'application/json' },
        options?.idempotencyKey,
      ),
      body: JSON.stringify(payload),
      signal: options?.signal,
    },
  );
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to resolve failed ingestion.');
  }
  return response.json();
}

function defaultAudioFilename(mimeType: string): string {
  const normalized = mimeType.toLowerCase();
  if (normalized.includes('wav')) return 'recording.wav';
  if (normalized.includes('mp4') || normalized.includes('m4a')) return 'recording.m4a';
  if (normalized.includes('ogg')) return 'recording.ogg';
  if (normalized.includes('mpeg') || normalized.includes('mp3')) return 'recording.mp3';
  return 'recording.webm';
}

export async function transcribeAudio(
  audioBlob: Blob,
  options?: { filename?: string; language?: string; signal?: AbortSignal },
): Promise<AudioTranscriptionResponseDTO> {
  const formData = new FormData();
  const filename = options?.filename ?? defaultAudioFilename(audioBlob.type);
  formData.append('file', audioBlob, filename);
  if (options?.language) {
    formData.append('language', options.language);
  }

  const response = await apiFetch(API_ENDPOINTS.AUDIO_TRANSCRIBE, {
    method: 'POST',
    body: formData,
    signal: options?.signal,
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to transcribe audio.');
  }

  return (await response.json()) as AudioTranscriptionResponseDTO;
}
