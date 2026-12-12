import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { OtpVerificationForm } from '@/components/auth/OtpVerificationForm';
import { SignupFlow } from '@/components/auth/SignupFlow';
import type {
  AuthCapabilitiesDTO,
  AuthSessionResponseDTO,
  SignupChallengeResponseDTO,
} from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
const mockPush = vi.fn();

const DEFAULT_CAPABILITIES: AuthCapabilitiesDTO = {
  email_signup: { enabled: true },
  oauth: {
    google: { enabled: true },
    github: { enabled: true },
  },
};

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: mockPush,
  }),
}));

function resetAuthStore() {
  useAuthStore.setState({
    accessToken: null,
    userId: null,
    email: null,
    displayName: null,
    workspaceId: null,
    workspaceName: null,
    orgId: null,
    role: null,
    isAuthenticated: false,
    isBootstrapping: false,
    authChecked: false,
  });
}

function makeChallengePayload(
  overrides: Partial<SignupChallengeResponseDTO> = {},
): SignupChallengeResponseDTO {
  return {
    status: 'verification_required',
    email: 'ada@wikime.dev',
    expires_in: 600,
    resend_cooldown_seconds: 60,
    ...overrides,
  };
}

function makeSessionPayload(): AuthSessionResponseDTO {
  return {
    access_token: 'signup.jwt.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_signup_1',
      email: 'ada@wikime.dev',
      display_name: 'Ada Lovelace',
    },
    workspace: {
      id: 'ws_signup_1',
      org_id: 'org_signup_1',
      name: 'Personal',
      role: 'owner',
    },
  };
}

function setupFetchMock(
  routes?: Record<string, (init?: RequestInit) => Response | Promise<Response>>,
) {
  const queue: Response[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    if (url === '/api/v1/auth/capabilities') {
      return new Response(JSON.stringify(DEFAULT_CAPABILITIES), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (routes && routes[url]) {
      return routes[url](init);
    }
    if (queue.length > 0) {
      return queue.shift() as Response;
    }
    return new Response(JSON.stringify({ detail: `Unexpected fetch: ${url}` }), {
      status: 500,
      headers: { 'Content-Type': 'application/json' },
    });
  });

  vi.stubGlobal('fetch', fetchMock);
  return {
    fetchMock,
    enqueue: (...responses: Response[]) => {
      queue.push(...responses);
    },
  };
}

async function advanceToOtpStep(
  user: ReturnType<typeof userEvent.setup>,
  enqueue: (...responses: Response[]) => void,
  challenge: SignupChallengeResponseDTO = makeChallengePayload(),
) {
  enqueue(
    new Response(JSON.stringify(challenge), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }),
  );

  render(<SignupFlow />);
  await waitFor(() =>
    expect(screen.getByRole('button', { name: /create account/i })).toBeEnabled(),
  );

  await user.type(screen.getByLabelText(/display name/i), '  Ada Lovelace  ');
  await user.type(screen.getByLabelText(/^email$/i), '  ada@wikime.dev  ');
  await user.type(screen.getByLabelText(/^password$/i), 'StrongPassphrase123!');
  await user.click(screen.getByRole('button', { name: /create account/i }));

  await screen.findByRole('heading', { name: /check your email/i });
  expect(
    screen.getByText('Enter the verification code sent to your email address.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /back to wikime/i })).toHaveAttribute('href', '/');
}

describe('SignupFlow & OtpVerificationForm', () => {
  let enqueueFetchResponse: (...responses: Response[]) => void;

  beforeEach(() => {
    resetAuthStore();
    mockReplace.mockReset();
    mockPush.mockReset();
    window.localStorage.clear();
    window.sessionStorage.clear();
    const { enqueue } = setupFetchMock();
    enqueueFetchResponse = enqueue;
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('validates display name, email, and minimum password length before making signup network calls', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);

    render(<SignupFlow />);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /create account/i })).toBeEnabled(),
    );

    await user.click(screen.getByRole('button', { name: /create account/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Display name is required.');
    expect(screen.getByLabelText(/display name/i)).toHaveFocus();
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/signup/start'),
    ).toHaveLength(0);

    await user.type(screen.getByLabelText(/display name/i), 'Ada Lovelace');
    await user.type(screen.getByLabelText(/^email$/i), 'not-an-email');
    await user.click(screen.getByRole('button', { name: /create account/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Please enter a valid email address.',
    );
    expect(screen.getByLabelText(/^email$/i)).toHaveFocus();
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/signup/start'),
    ).toHaveLength(0);

    await user.clear(screen.getByLabelText(/^email$/i));
    await user.type(screen.getByLabelText(/^email$/i), 'ada@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'short7');
    await user.click(screen.getByRole('button', { name: /create account/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Password must be at least 8 characters.',
    );
    expect(screen.getByLabelText(/^password$/i)).toHaveFocus();
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/signup/start'),
    ).toHaveLength(0);
  });

  it('renders duplicate email error alert with Sign in instead link on 409 EMAIL_ALREADY_EXISTS', async () => {
    const user = userEvent.setup();
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'EMAIL_ALREADY_EXISTS',
            message: 'An account with this email already exists.',
          },
        }),
        {
          status: 409,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );

    render(<SignupFlow />);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /create account/i })).toBeEnabled(),
    );

    await user.type(screen.getByLabelText(/display name/i), 'Ada Lovelace');
    await user.type(screen.getByLabelText(/^email$/i), 'ada@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'StrongPassphrase123!');
    await user.click(screen.getByRole('button', { name: /create account/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('An account with this email already exists.');
    const signInLink = screen.getByRole('link', { name: /sign in instead/i });
    expect(signInLink).toHaveAttribute('href', '/login');
  });

  it('preserves display name and email on 503 EMAIL_DELIVERY_FAILED for retry', async () => {
    const user = userEvent.setup();
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'EMAIL_DELIVERY_FAILED',
            message: 'Unable to deliver verification email right now.',
          },
        }),
        {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );

    render(<SignupFlow />);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /create account/i })).toBeEnabled(),
    );

    await user.type(screen.getByLabelText(/display name/i), 'Ada Lovelace');
    await user.type(screen.getByLabelText(/^email$/i), 'ada@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'StrongPassphrase123!');
    await user.click(screen.getByRole('button', { name: /create account/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Unable to deliver verification email right now.');
    expect(screen.getByLabelText(/display name/i)).toHaveValue('Ada Lovelace');
    expect(screen.getByLabelText(/^email$/i)).toHaveValue('ada@wikime.dev');
  });

  it('transitions to 6-slot OTP step on signup/start without persisting password or OTP to storage', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);

    await advanceToOtpStep(user, enqueueFetchResponse);

    const signupStartCalls = fetchMock.mock.calls.filter(
      ([url]) => url === '/api/v1/auth/signup/start',
    );
    expect(signupStartCalls).toHaveLength(1);
    const [url, init] = signupStartCalls[0];
    expect(url).toBe('/api/v1/auth/signup/start');
    expect(init?.method).toBe('POST');
    expect(init?.credentials).toBe('include');
    expect(JSON.parse(String(init?.body))).toEqual({
      display_name: 'Ada Lovelace',
      email: 'ada@wikime.dev',
      password: 'StrongPassphrase123!',
    });

    for (let i = 1; i <= 6; i += 1) {
      expect(screen.getByLabelText(`Digit ${i} of 6`)).toBeInTheDocument();
    }

    const storageDump = [
      ...Object.entries(window.localStorage),
      ...Object.entries(window.sessionStorage),
    ]
      .flat()
      .join(' ');
    expect(storageDump).not.toContain('StrongPassphrase123!');
    expect(storageDump).not.toContain('123456');
  });

  it('returns to signup details preserving display name and email with password cleared on Use a different email', async () => {
    const user = userEvent.setup();
    await advanceToOtpStep(user, enqueueFetchResponse);

    await user.click(screen.getByRole('button', { name: /use a different email/i }));

    expect(
      await screen.findByRole('heading', { name: /create your wikime account/i }),
    ).toBeVisible();
    expect(screen.getByLabelText(/display name/i)).toHaveValue('  Ada Lovelace  ');
    expect(screen.getByLabelText(/^email$/i)).toHaveValue('ada@wikime.dev');
    expect(screen.getByLabelText(/^password$/i)).toHaveValue('');
  });

  it('supports single-digit auto-advance, Backspace correction across slots, and 6-digit paste', async () => {
    const user = userEvent.setup();
    render(
      <OtpVerificationForm
        email="ada@wikime.dev"
        initialCooldownSeconds={60}
        onBackToSignup={vi.fn()}
      />,
    );

    const slot1 = screen.getByLabelText('Digit 1 of 6');
    const slot2 = screen.getByLabelText('Digit 2 of 6');
    const slot3 = screen.getByLabelText('Digit 3 of 6');
    const slot4 = screen.getByLabelText('Digit 4 of 6');
    const slot5 = screen.getByLabelText('Digit 5 of 6');
    const slot6 = screen.getByLabelText('Digit 6 of 6');

    expect(slot1).toHaveFocus();
    await user.keyboard('4');
    expect(slot1).toHaveValue('4');
    expect(slot2).toHaveFocus();

    await user.keyboard('2');
    expect(slot2).toHaveValue('2');
    expect(slot3).toHaveFocus();

    // Backspace from empty slot 3 clears slot 2 and focuses slot 2
    await user.keyboard('{Backspace}');
    expect(slot2).toHaveValue('');
    expect(slot2).toHaveFocus();

    // Backspace from occupied slot 1 clears slot 1
    await user.click(slot1);
    await user.keyboard('{Backspace}');
    expect(slot1).toHaveValue('');

    // Paste 6-digit code across all 6 slots
    await user.click(slot1);
    await user.paste('123456');

    expect(slot1).toHaveValue('1');
    expect(slot2).toHaveValue('2');
    expect(slot3).toHaveValue('3');
    expect(slot4).toHaveValue('4');
    expect(slot5).toHaveValue('5');
    expect(slot6).toHaveValue('6');
    expect(slot6).toHaveFocus();
  });

  it('handles OTP_INVALID, OTP_EXPIRED, OTP_MAX_ATTEMPTS lockout, and EMAIL_ALREADY_EXISTS errors', async () => {
    const user = userEvent.setup();

    render(
      <OtpVerificationForm
        email="ada@wikime.dev"
        initialCooldownSeconds={30}
        onBackToSignup={vi.fn()}
      />,
    );

    await user.click(screen.getByLabelText('Digit 1 of 6'));
    await user.paste('111111');

    // 1. OTP_INVALID with attempts_remaining
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'OTP_INVALID',
            message: 'Invalid verification code.',
            attempts_remaining: 3,
          },
        }),
        { status: 400, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await user.click(screen.getByRole('button', { name: /verify email/i }));

    let alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Invalid verification code.');
    expect(alert).toHaveTextContent('3 attempts remaining.');
    expect(screen.getByRole('button', { name: /verify email/i })).toBeEnabled();

    // 2. OTP_EXPIRED
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'OTP_EXPIRED',
            message: 'This verification code has expired.',
          },
        }),
        { status: 410, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await user.click(screen.getByRole('button', { name: /verify email/i }));

    alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/expired/i);
    expect(screen.getByRole('button', { name: /resend code/i })).toBeEnabled();

    // 3. EMAIL_ALREADY_EXISTS during verify
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'EMAIL_ALREADY_EXISTS',
            message: 'An account with this email already exists.',
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await user.click(screen.getByRole('button', { name: /verify email/i }));

    alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('An account with this email already exists.');
    expect(screen.getByRole('link', { name: /sign in instead/i })).toHaveAttribute(
      'href',
      '/login',
    );

    // 4. OTP_MAX_ATTEMPTS disables Verify email
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'OTP_MAX_ATTEMPTS',
            message: 'Too many incorrect verification attempts.',
          },
        }),
        { status: 423, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await user.click(screen.getByRole('button', { name: /verify email/i }));

    alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/too many incorrect verification attempts/i);
    expect(screen.getByRole('button', { name: /verify email/i })).toBeDisabled();
  });

  it('ticks down resend countdown, calls signup/resend, clears digits/lockout, and resets cooldown', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.mocked(global.fetch);

    render(
      <OtpVerificationForm
        email="ada@wikime.dev"
        initialCooldownSeconds={2}
        onBackToSignup={vi.fn()}
      />,
    );

    const slot1 = screen.getByLabelText('Digit 1 of 6');
    fireEvent.paste(slot1, {
      clipboardData: {
        getData: () => '999999',
      },
    });

    // Lock out via OTP_MAX_ATTEMPTS
    enqueueFetchResponse(
      new Response(
        JSON.stringify({
          detail: {
            code: 'OTP_MAX_ATTEMPTS',
            message: 'Too many incorrect verification attempts.',
          },
        }),
        { status: 423, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /verify email/i }));
      await Promise.resolve();
    });

    expect(screen.getByRole('button', { name: /verify email/i })).toBeDisabled();

    const resendBtn = screen.getByRole('button', { name: /resend code/i });
    expect(resendBtn).toBeDisabled();
    expect(resendBtn).toHaveTextContent('Resend code in 2s');

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(resendBtn).toHaveTextContent('Resend code in 1s');
    expect(resendBtn).toBeDisabled();

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(resendBtn).toHaveTextContent('Resend code');
    expect(resendBtn).toBeEnabled();

    enqueueFetchResponse(
      new Response(
        JSON.stringify(
          makeChallengePayload({
            resend_cooldown_seconds: 45,
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    await act(async () => {
      fireEvent.click(resendBtn);
      await Promise.resolve();
    });

    expect(fetchMock).toHaveBeenLastCalledWith('/api/v1/auth/signup/resend', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email: 'ada@wikime.dev' }),
    });

    expect(screen.getByRole('status')).toHaveTextContent('Sent a new 6-digit code.');
    expect(screen.getByLabelText('Digit 1 of 6')).toHaveValue('');
    expect(screen.getByLabelText('Digit 6 of 6')).toHaveValue('');
    expect(screen.getByRole('button', { name: /verify email/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /resend code/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /resend code/i })).toHaveTextContent(
      'Resend code in 45s',
    );
  });

  it('verifies valid OTP via POST /api/v1/auth/signup/verify, populates authStore, and redirects to /chat', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);

    await advanceToOtpStep(user, enqueueFetchResponse);

    const session = makeSessionPayload();
    enqueueFetchResponse(
      new Response(JSON.stringify(session), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await user.click(screen.getByLabelText('Digit 1 of 6'));
    await user.paste('123456');
    await user.click(screen.getByRole('button', { name: /verify email/i }));

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat');
    });

    const verifyCalls = fetchMock.mock.calls.filter(
      ([url]) => url === '/api/v1/auth/signup/verify',
    );
    expect(verifyCalls).toHaveLength(1);
    const [verifyUrl, verifyInit] = verifyCalls[0];
    expect(verifyUrl).toBe('/api/v1/auth/signup/verify');
    expect(verifyInit?.method).toBe('POST');
    expect(verifyInit?.credentials).toBe('include');
    expect(JSON.parse(String(verifyInit?.body))).toEqual({
      email: 'ada@wikime.dev',
      code: '123456',
    });

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.accessToken).toBe('signup.jwt.token');
    expect(state.email).toBe('ada@wikime.dev');
    expect(state.displayName).toBe('Ada Lovelace');
    expect(state.workspaceName).toBe('Personal');
  });
});
