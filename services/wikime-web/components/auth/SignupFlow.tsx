'use client';

import React, { useCallback, useRef, useState } from 'react';
import Link from 'next/link';
import { AlertCircle, Check, Eye, EyeOff, Loader2 } from 'lucide-react';
import {
  AUTH_ERROR_BOX_CLASS,
  AUTH_INLINE_LINK_CLASS,
  AUTH_INPUT_CLASS,
  AUTH_PASSWORD_INPUT_CLASS,
  AUTH_PRIMARY_BTN_CLASS,
  AuthCard,
  AuthCardFooter,
  AuthCardLogo,
  AuthStepHeight,
} from '@/components/auth/AuthCard';
import { OtpVerificationForm } from '@/components/auth/OtpVerificationForm';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { Collapse } from '@/components/motion/Collapse';
import { ApiError, startEmailSignup } from '@/lib/apiClient';
import type { AuthCapabilitiesDTO, SignupChallengeResponseDTO } from '@/lib/dtos';
import { cn } from '@/lib/utils';

type SignupStep = 'details' | 'verify';
type SignupErrorField = 'displayName' | 'email' | 'password' | 'all' | null;
type SignupErrorKind = 'validation' | 'duplicate_email' | 'delivery_failed' | 'general' | null;

function formatRetryWindow(seconds: number): string {
  const totalSeconds = Math.max(1, Math.ceil(seconds));
  if (totalSeconds < 60) {
    return `${totalSeconds} ${totalSeconds === 1 ? 'second' : 'seconds'}`;
  }
  const minutes = Math.floor(totalSeconds / 60);
  const remainingSeconds = totalSeconds % 60;
  if (remainingSeconds === 0) {
    return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
  }
  return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'} and ${remainingSeconds} ${
    remainingSeconds === 1 ? 'second' : 'seconds'
  }`;
}

export function SignupFlow() {
  const [step, setStep] = useState<SignupStep>('details');
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [emailSignupEnabled, setEmailSignupEnabled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorField, setErrorField] = useState<SignupErrorField>(null);
  const [errorKind, setErrorKind] = useState<SignupErrorKind>(null);
  const [challenge, setChallenge] = useState<SignupChallengeResponseDTO | null>(null);

  const displayNameRef = useRef<HTMLInputElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);

  const errorAlertId = 'signup-form-error';

  const handleCapabilitiesLoaded = useCallback((capabilities: AuthCapabilitiesDTO) => {
    setEmailSignupEnabled(capabilities.email_signup.enabled);
  }, []);

  const clearError = () => {
    if (error) {
      setError(null);
      setErrorField(null);
      setErrorKind(null);
    }
  };

  const validateDetails = (): boolean => {
    const trimmedName = displayName.trim();
    if (!trimmedName) {
      setError('Display name is required.');
      setErrorField('displayName');
      setErrorKind('validation');
      displayNameRef.current?.focus();
      return false;
    }

    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setError('Email is required.');
      setErrorField('email');
      setErrorKind('validation');
      emailRef.current?.focus();
      return false;
    }

    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (!emailRegex.test(trimmedEmail)) {
      setError('Please enter a valid email address.');
      setErrorField('email');
      setErrorKind('validation');
      emailRef.current?.focus();
      return false;
    }

    if (!password) {
      setError('Password is required.');
      setErrorField('password');
      setErrorKind('validation');
      passwordRef.current?.focus();
      return false;
    }

    if (password.length < 8) {
      setError('Password must be at least 8 characters.');
      setErrorField('password');
      setErrorKind('validation');
      passwordRef.current?.focus();
      return false;
    }

    setError(null);
    setErrorField(null);
    setErrorKind(null);
    return true;
  };

  const handleStartSignup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!emailSignupEnabled || isLoading || !validateDetails()) return;

    setIsLoading(true);
    try {
      const nextChallenge = await startEmailSignup({
        display_name: displayName.trim(),
        email: email.trim(),
        password,
      });
      setChallenge(nextChallenge);
      setPassword('');
      setShowPassword(false);
      setError(null);
      setErrorField(null);
      setErrorKind(null);
      setStep('verify');
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === 'EMAIL_ALREADY_EXISTS' || err.status === 409) {
          setError(err.message || 'An account with this email already exists.');
          setErrorField('email');
          setErrorKind('duplicate_email');
        } else if (err.code === 'EMAIL_DELIVERY_FAILED' || err.status === 503) {
          setError(
            err.message ||
              'Unable to deliver the verification email right now. Your details are still here — please try again shortly.',
          );
          setErrorField('all');
          setErrorKind('delivery_failed');
        } else if (err.status === 429) {
          const retryWindow =
            typeof err.retryAfter === 'number' && err.retryAfter > 0
              ? ` Please wait ${formatRetryWindow(err.retryAfter)} before trying again.`
              : ' Please wait a moment and try again.';
          setError(`Too many signup attempts.${retryWindow}`);
          setErrorField('all');
          setErrorKind('general');
        } else {
          setError(err.message || 'Unable to create your account right now. Please try again.');
          setErrorField('all');
          setErrorKind('general');
        }
      } else {
        setError(
          'Unable to reach the authentication service. Please check your connection and try again.',
        );
        setErrorField('all');
        setErrorKind('general');
      }
    } finally {
      setIsLoading(false);
    }
  };

  const isDisplayNameInvalid = errorField === 'displayName' || errorField === 'all';
  const isEmailInvalid = errorField === 'email' || errorField === 'all';
  const isPasswordInvalid = errorField === 'password' || errorField === 'all';
  const hasMinPasswordLength = password.length >= 8;
  const formDisabled = isLoading || !emailSignupEnabled;

  return (
    <AuthCard>
      <AuthStepHeight stepKey={step}>
        {step === 'verify' ? (
          <OtpVerificationForm
            email={challenge?.email || email.trim()}
            initialCooldownSeconds={challenge?.resend_cooldown_seconds ?? 60}
            onBackToSignup={() => {
              setError(null);
              setErrorField(null);
              setErrorKind(null);
              setStep('details');
            }}
            embedded
          />
        ) : (
          <div key="details" className="wm-auth-content-in">
            <div className="flex flex-col items-center text-center mb-6">
              <AuthCardLogo />
              <h1 className="text-[22px] leading-tight font-semibold tracking-[-0.025em] text-white">
                Create your WikiMe account
              </h1>
              <p className="text-sm text-[#888888] mt-1.5">
                Start saving knowledge you can return to.
              </p>
            </div>

            {!emailSignupEnabled && (
              <div
                role="status"
                aria-live="polite"
                className="mb-5 p-3 rounded-[6px] bg-black border border-[#333333] text-[#888888] text-xs leading-5"
              >
                Email sign-up is not enabled in this environment. Use an enabled sign-in provider or
                sign in with an existing account.
              </div>
            )}

            <Collapse open={!!error}>
              <div
                id={errorAlertId}
                role="alert"
                aria-live="assertive"
                className={AUTH_ERROR_BOX_CLASS}
              >
                <AlertCircle
                  className="w-4 h-4 shrink-0 text-[#e5484d] mt-0.5"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <div className="space-y-1">
                  <p>{error}</p>
                  {errorKind === 'duplicate_email' && (
                    <p>
                      <Link href="/login" className={AUTH_INLINE_LINK_CLASS}>
                        Sign in instead
                      </Link>
                    </p>
                  )}
                </div>
              </div>
            </Collapse>

            <form onSubmit={handleStartSignup} noValidate className="space-y-4">
              <div>
                <label
                  htmlFor="display-name"
                  className="block text-xs font-medium text-[#a1a1a6] mb-1.5"
                >
                  Display name
                </label>
                <input
                  ref={displayNameRef}
                  id="display-name"
                  name="displayName"
                  type="text"
                  autoComplete="name"
                  value={displayName}
                  onChange={(e) => {
                    setDisplayName(e.target.value);
                    clearError();
                  }}
                  placeholder="Ada Lovelace"
                  disabled={formDisabled}
                  aria-invalid={isDisplayNameInvalid}
                  aria-describedby={isDisplayNameInvalid && error ? errorAlertId : undefined}
                  className={AUTH_INPUT_CLASS}
                />
              </div>

              <div>
                <label htmlFor="email" className="block text-xs font-medium text-[#a1a1a6] mb-1.5">
                  Email
                </label>
                <input
                  ref={emailRef}
                  id="email"
                  name="email"
                  type="email"
                  autoComplete="email"
                  inputMode="email"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    clearError();
                  }}
                  placeholder="name@example.com"
                  disabled={formDisabled}
                  aria-invalid={isEmailInvalid}
                  aria-describedby={isEmailInvalid && error ? errorAlertId : undefined}
                  className={AUTH_INPUT_CLASS}
                />
              </div>

              <div>
                <label
                  htmlFor="password"
                  className="block text-xs font-medium text-[#a1a1a6] mb-1.5"
                >
                  Password
                </label>
                <div className="relative">
                  <input
                    ref={passwordRef}
                    id="password"
                    name="password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    value={password}
                    onChange={(e) => {
                      setPassword(e.target.value);
                      clearError();
                    }}
                    placeholder="At least 8 characters"
                    disabled={formDisabled}
                    aria-invalid={isPasswordInvalid}
                    aria-describedby={isPasswordInvalid && error ? errorAlertId : undefined}
                    className={AUTH_PASSWORD_INPUT_CLASS}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    disabled={formDisabled}
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                    aria-pressed={showPassword}
                    className="absolute right-0 top-0 flex items-center justify-center w-11 h-11 min-w-[44px] min-h-[44px] rounded-[6px] text-[#888888] hover:text-white transition-[color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
                  >
                    {showPassword ? (
                      <EyeOff className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
                    ) : (
                      <Eye className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
                    )}
                  </button>
                </div>
                <div
                  data-testid="password-requirement-length"
                  data-met={hasMinPasswordLength ? 'true' : 'false'}
                  className={cn(
                    'mt-2 flex items-center gap-1.5 text-xs transition-colors duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                    hasMinPasswordLength ? 'text-[#4cc38a]' : 'text-[#888888]',
                  )}
                >
                  <Check
                    className={cn(
                      'w-3.5 h-3.5 shrink-0 transition-[color,transform,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                      hasMinPasswordLength
                        ? 'text-[#4cc38a] opacity-100 scale-100'
                        : 'text-[#666666] opacity-60 scale-90',
                    )}
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <span>At least 8 characters</span>
                </div>
              </div>

              <button
                type="submit"
                disabled={formDisabled}
                className={cn(AUTH_PRIMARY_BTN_CLASS, 'mt-2')}
              >
                {isLoading ? (
                  <>
                    <Loader2
                      className="w-4 h-4 animate-spin motion-reduce:animate-none"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <span>Sending verification code</span>
                  </>
                ) : (
                  <span>Create account</span>
                )}
              </button>
            </form>

            <SocialAuthButtons
              disabled={isLoading}
              onCapabilitiesLoaded={handleCapabilitiesLoaded}
            />

            <p className="mt-5 text-center text-sm text-[#888888]">
              Already have an account?{' '}
              <Link href="/login" className={AUTH_INLINE_LINK_CLASS}>
                Sign in
              </Link>
            </p>

            <AuthCardFooter />
          </div>
        )}
      </AuthStepHeight>
    </AuthCard>
  );
}
