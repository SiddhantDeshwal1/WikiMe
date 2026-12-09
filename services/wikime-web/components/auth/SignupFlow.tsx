'use client';

import { Collapse } from '@/components/motion/Collapse';

import React, { useState } from 'react';
import Link from 'next/link';
import { AlertCircle, Eye, EyeOff, Loader2 } from 'lucide-react';
import { OtpVerificationForm } from '@/components/auth/OtpVerificationForm';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { ApiError, startEmailSignup } from '@/lib/apiClient';
import type { AuthCapabilitiesDTO, SignupChallengeResponseDTO } from '@/lib/dtos';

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

  const errorAlertId = 'signup-form-error';

  const handleCapabilitiesLoaded = (capabilities: AuthCapabilitiesDTO) => {
    setEmailSignupEnabled(capabilities.email_signup.enabled);
  };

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
      return false;
    }

    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setError('Email is required.');
      setErrorField('email');
      setErrorKind('validation');
      return false;
    }

    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (!emailRegex.test(trimmedEmail)) {
      setError('Please enter a valid email address.');
      setErrorField('email');
      setErrorKind('validation');
      return false;
    }

    if (!password) {
      setError('Password is required.');
      setErrorField('password');
      setErrorKind('validation');
      return false;
    }

    if (password.length < 8) {
      setError('Password must be at least 8 characters.');
      setErrorField('password');
      setErrorKind('validation');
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

  if (step === 'verify') {
    return (
      <OtpVerificationForm
        email={challenge?.email || email.trim()}
        initialCooldownSeconds={challenge?.resend_cooldown_seconds ?? 60}
        onBackToSignup={() => {
          setError(null);
          setErrorField(null);
          setErrorKind(null);
          setStep('details');
        }}
      />
    );
  }

  const isDisplayNameInvalid = errorField === 'displayName' || errorField === 'all';
  const isEmailInvalid = errorField === 'email' || errorField === 'all';
  const isPasswordInvalid = errorField === 'password' || errorField === 'all';
  const formDisabled = isLoading || !emailSignupEnabled;

  return (
    <div className="w-full max-w-md bg-[var(--bg-card,#19191B)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] rounded-2xl p-6 sm:p-8">
      <div className="flex flex-col items-center text-center mb-6">
        <p className="mb-2 font-mono text-xs tabular-nums text-[var(--text-muted,#85858B)]">
          Step 1 of 2
        </p>
        <h1 className="text-xl font-medium text-[var(--text-primary,#EDEDED)]">
          Create your WikiMe account
        </h1>
        <p className="text-sm text-[var(--text-secondary,#A1A1A6)] mt-1">
          Start your personal knowledge and recall index
        </p>
      </div>

      <SocialAuthButtons disabled={isLoading} onCapabilitiesLoaded={handleCapabilitiesLoaded} />

      {!emailSignupEnabled && (
        <div
          role="status"
          aria-live="polite"
          className="mb-5 p-3 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-secondary,#A1A1A6)] text-xs leading-5"
        >
          Email sign-up is not enabled in this environment. Use an enabled sign-in provider or sign
          in with an existing account.
        </div>
      )}

      <Collapse open={!!error}>
        <div
          id={errorAlertId}
          role="alert"
          aria-live="assertive"
          className="mb-5 p-3 rounded-lg bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] border border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] text-[var(--semantic-negative-text,#F2A2A5)] text-xs leading-4 flex items-start gap-2 animate-in fade-in duration-150 motion-reduce:animate-none"
        >
          <AlertCircle
            className="w-4 h-4 shrink-0 text-[var(--semantic-negative,#E5484D)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <div className="space-y-1">
            <p>{error}</p>
            {errorKind === 'duplicate_email' && (
              <p>
                <Link
                  href="/login"
                  className="font-medium text-[var(--text-primary,#EDEDED)] underline underline-offset-4 decoration-[var(--border-strong,rgba(237,237,237,0.14))] hover:decoration-[var(--accent-ring,#7CA6F8)] transition-[color,text-decoration-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] rounded-sm"
                >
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
            className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)] mb-2"
          >
            Display name
          </label>
          <input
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
            className="w-full h-11 px-3 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-primary,#EDEDED)] text-sm placeholder:text-[var(--text-muted,#85858B)] caret-[var(--accent,#4B83F2)] focus:border-[var(--border-strong,rgba(237,237,237,0.14))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] aria-[invalid=true]:border-[var(--semantic-negative,#E5484D)] transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed"
          />
        </div>

        <div>
          <label
            htmlFor="email"
            className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)] mb-2"
          >
            Email
          </label>
          <input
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
            className="w-full h-11 px-3 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-primary,#EDEDED)] text-sm placeholder:text-[var(--text-muted,#85858B)] caret-[var(--accent,#4B83F2)] focus:border-[var(--border-strong,rgba(237,237,237,0.14))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] aria-[invalid=true]:border-[var(--semantic-negative,#E5484D)] transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed"
          />
        </div>

        <div>
          <label
            htmlFor="password"
            className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)] mb-2"
          >
            Password
          </label>
          <div className="relative">
            <input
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
              className="w-full h-11 pl-3 pr-11 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-primary,#EDEDED)] text-sm placeholder:text-[var(--text-muted,#85858B)] caret-[var(--accent,#4B83F2)] focus:border-[var(--border-strong,rgba(237,237,237,0.14))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] aria-[invalid=true]:border-[var(--semantic-negative,#E5484D)] transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed"
            />
            <button
              type="button"
              onClick={() => setShowPassword((prev) => !prev)}
              disabled={formDisabled}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              aria-pressed={showPassword}
              className="absolute right-1 top-1 flex items-center justify-center w-9 h-9 rounded-sm text-[var(--text-muted,#85858B)] hover:text-[var(--text-primary,#EDEDED)] hover:bg-[var(--bg-hover,#2B2B2E)] transition-[color,background-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
            >
              {showPassword ? (
                <EyeOff className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              ) : (
                <Eye className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        <button
          type="submit"
          disabled={formDisabled}
          className="w-full h-11 rounded-lg bg-[var(--btn-primary-bg,#EDEDED)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] text-[var(--btn-primary-ink,#141415)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] font-medium text-sm transition-[color,background-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#19191B)] disabled:opacity-50 disabled:cursor-not-allowed mt-2"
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

      <p className="mt-6 text-center text-xs text-[var(--text-secondary,#A1A1A6)]">
        Already have an account?{' '}
        <Link
          href="/login"
          className="font-medium text-[var(--text-primary,#EDEDED)] underline underline-offset-4 decoration-[var(--border-strong,rgba(237,237,237,0.14))] hover:decoration-[var(--accent-ring,#7CA6F8)] transition-[color,text-decoration-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] rounded-sm"
        >
          Sign in
        </Link>
      </p>
    </div>
  );
}
