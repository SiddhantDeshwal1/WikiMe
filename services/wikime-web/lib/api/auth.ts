import { API_ENDPOINTS, getIdentityUnlinkUrl, getOAuthLinkStartUrl } from '@/lib/constants';
import type {
  AuthCapabilitiesDTO,
  AuthIdentitiesResponseDTO,
  AuthMeResponseDTO,
  AuthSessionResponseDTO,
  LoginRequestDTO,
  OAuthExchangeRequestDTO,
  OAuthLinkStartResponseDTO,
  OAuthProviderType,
  SignupChallengeResponseDTO,
  SignupResendRequestDTO,
  SignupStartRequestDTO,
  SignupVerifyRequestDTO,
  UpdateUserPreferencesRequestDTO,
} from '@/lib/dtos';
import { authStore } from '@/stores/authStore';
import { ApiError, apiFetch, parseApiErrorResponse, parseRetryAfterHeader } from '@/lib/api/http';

export const DEFAULT_AUTH_CAPABILITIES: AuthCapabilitiesDTO = {
  email_signup: { enabled: false },
  oauth: {
    google: { enabled: false },
    github: { enabled: false },
  },
};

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
