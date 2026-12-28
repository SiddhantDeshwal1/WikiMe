import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as apiClient from '@/lib/apiClient';
import { authStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';

describe('V1_055 apiClient facade & core HTTP characterization', () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    authStore.clearAuth();
    useChatStore.getState().resetChat();
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('exports every expected domain symbol on the @/lib/apiClient barrel facade', () => {
    const expected = [
      'AUTH_EXPIRED_MESSAGE',
      'ApiError',
      'DEFAULT_AUTH_CAPABILITIES',
      'DEFAULT_CHAT_CAPABILITIES',
      'registerQueryClient',
      'getRegisteredQueryClient',
      'clearWorkspaceAndSessionCaches',
      'generateIdempotencyKey',
      'refreshSession',
      'refreshAccessToken',
      'apiFetch',
      'loginWithPassword',
      'logoutSession',
      'startEmailSignup',
      'resendSignupOtp',
      'verifySignupOtp',
      'exchangeOAuthCode',
      'fetchConnectedIdentities',
      'startOAuthProviderLink',
      'unlinkOAuthProvider',
      'fetchAuthMe',
      'updateUserPreferences',
      'getChatCapabilities',
      'fetchTokenUsage',
      'fetchAuthCapabilities',
      'submitIngest',
      'listIngests',
      'getIngest',
      'listIngestAssertions',
      'listIngestUnits',
      'decideIngestUnit',
      'submitIngestCorrection',
      'patchIngest',
      'confirmIngest',
      'discardIngest',
      'retryIngest',
      'listMemories',
      'getMemory',
      'getMemoryEvidence',
      'deleteMemory',
      'submitMemoryCorrection',
      'searchKnowledge',
      'listConflicts',
      'resolveConflict',
      'listConversations',
      'getConversation',
      'deleteConversation',
      'listDeadReports',
      'resolveDeadReport',
      'transcribeAudio',
    ];
    for (const key of expected) {
      expect(key in apiClient, `Missing apiClient export: ${key}`).toBe(true);
    }
  });

  it('deduplicates concurrent 401 refreshes into a single /auth/refresh call', async () => {
    authStore.setSession({
      access_token: 'expired-tok',
      token_type: 'bearer',
      expires_in: 900,
      user: {
        id: 'u1',
        email: 'a@wikime.dev',
        display_name: 'A',
      },
      workspace: {
        id: 'w1',
        name: 'Personal',
        org_id: 'o1',
        role: 'owner',
      },
    });

    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/refresh')) {
        refreshCalls += 1;
        await new Promise((r) => setTimeout(r, 20));
        return new Response(
          JSON.stringify({
            access_token: 'fresh-tok',
            token_type: 'bearer',
            expires_in: 900,
            user: {
              id: 'u1',
              email: 'a@wikime.dev',
              display_name: 'A',
            },
            workspace: {
              id: 'w1',
              name: 'Personal',
              org_id: 'o1',
              role: 'owner',
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      const authHeader = new Headers(init?.headers).get('Authorization');
      if (authHeader === 'Bearer expired-tok') {
        return new Response(JSON.stringify({ detail: 'expired' }), { status: 401 });
      }
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    global.fetch = fetchMock as typeof global.fetch;

    const [r1, r2] = await Promise.all([
      apiClient.apiFetch('/api/v1/memories'),
      apiClient.apiFetch('/api/v1/conversations'),
    ]);
    expect(r1.status).toBe(200);
    expect(r2.status).toBe(200);
    expect(refreshCalls).toBe(1);
  });

  it('skips auth refresh on /auth/login and captures unaccepted draft when refresh expires', async () => {
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ detail: 'no' }), { status: 401 }),
    );
    global.fetch = fetchMock as typeof global.fetch;

    const loginResp = await apiClient.apiFetch('/api/v1/auth/login', { method: 'POST' });
    expect(loginResp.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    useChatStore.getState().beginOptimisticTurn('req-draft-1', 'Keep my draft safe');
    const expiredResp = await apiClient.apiFetch('/api/v1/memories');
    expect(expiredResp.status).toBe(401);
    expect(useChatStore.getState().restoredDraft).toBe('Keep my draft safe');
    expect(useChatStore.getState().authExpiredMessage).toBe(apiClient.AUTH_EXPIRED_MESSAGE);
  });

  it('attaches Idempotency-Key header on mutations and preserves ApiError fields', async () => {
    let seenKey: string | null = null;
    global.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      seenKey = new Headers(init?.headers).get('Idempotency-Key');
      return new Response(
        JSON.stringify({
          code: 'RATE_LIMITED',
          message: 'Slow down',
          attempts_remaining: 2,
        }),
        {
          status: 429,
          headers: { 'Content-Type': 'application/json', 'Retry-After': '15' },
        },
      );
    }) as typeof global.fetch;

    await expect(apiClient.discardIngest('ing-1', { review_revision: 1 })).rejects.toMatchObject({
      name: 'ApiError',
      status: 429,
      code: 'RATE_LIMITED',
      retryAfter: 15,
      attemptsRemaining: 2,
    });
    expect(seenKey).toBeTruthy();
  });
});
