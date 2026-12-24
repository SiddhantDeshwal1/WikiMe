'use client';

import React, { useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { AlertCircle, Loader2, Eye, EyeOff } from 'lucide-react';
import { Collapse } from '@/components/motion/Collapse';
import {
  AUTH_ERROR_BOX_CLASS,
  AUTH_INLINE_LINK_CLASS,
  AUTH_INPUT_CLASS,
  AUTH_PASSWORD_INPUT_CLASS,
  AUTH_PRIMARY_BTN_CLASS,
  AuthCard,
  AuthCardFooter,
  AuthCardLogo,
} from '@/components/auth/AuthCard';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { loginWithPassword, ApiError } from '@/lib/apiClient';
import { useChatStore } from '@/stores/chatStore';
import { cn } from '@/lib/utils';

type ErrorField = 'email' | 'password' | 'both' | null;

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

export function LoginForm() {
  const router = useRouter();
  const authExpiredMessage = useChatStore((s) => s.authExpiredMessage);
  const restoredDraft = useChatStore((s) => s.restoredDraft);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorField, setErrorField] = useState<ErrorField>(null);
  const [isLoading, setIsLoading] = useState(false);

  const errorAlertId = 'login-form-error';

  const clearError = () => {
    if (error) {
      setError(null);
      setErrorField(null);
    }
  };

  const validateForm = (): boolean => {
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setError('Email is required.');
      setErrorField('email');
      emailRef.current?.focus();
      return false;
    }
    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (!emailRegex.test(trimmedEmail)) {
      setError('Please enter a valid email address.');
      setErrorField('email');
      emailRef.current?.focus();
      return false;
    }
    if (!password) {
      setError('Password is required.');
      setErrorField('password');
      passwordRef.current?.focus();
      return false;
    }
    setError(null);
    setErrorField(null);
    return true;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isLoading || !validateForm()) return;

    setIsLoading(true);
    try {
      await loginWithPassword(email.trim(), password);
      router.replace('/chat');
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setError('Invalid email or password.');
          setErrorField('both');
        } else if (err.status === 423) {
          const retryWindow =
            typeof err.retryAfter === 'number' && err.retryAfter > 0
              ? ` Try again in ${formatRetryWindow(err.retryAfter)}.`
              : ' Please try again later.';
          setError(
            `Account temporarily locked due to too many failed sign-in attempts.${retryWindow}`,
          );
          setErrorField('both');
        } else if (err.status === 429) {
          const retryWindow =
            typeof err.retryAfter === 'number' && err.retryAfter > 0
              ? ` Please wait ${formatRetryWindow(err.retryAfter)} before trying again.`
              : ' Please wait a moment and try again.';
          setError(`Too many sign-in attempts.${retryWindow}`);
          setErrorField('both');
        } else {
          setError(err.message || 'Unable to sign in right now. Please try again.');
          setErrorField('both');
        }
      } else {
        setError(
          'Unable to reach the authentication service. Please check your connection and try again.',
        );
        setErrorField('both');
      }
    } finally {
      setIsLoading(false);
    }
  };

  const isEmailInvalid = errorField === 'email' || errorField === 'both';
  const isPasswordInvalid = errorField === 'password' || errorField === 'both';

  return (
    <AuthCard>
      <div className="wm-auth-content-in">
        {/* Header */}
        <div className="flex flex-col items-center text-center mb-6">
          <AuthCardLogo />
          <h1 className="text-[22px] leading-tight font-semibold tracking-[-0.025em] text-white">
            Welcome back to WikiMe
          </h1>
          <p className="text-sm text-[#888888] mt-1.5">
            Sign in to your personal knowledge workspace.
          </p>
        </div>

        {/* Session-Expired Banner (preserves unaccepted chat draft across 401 redirect) */}
        {authExpiredMessage && !error && (
          <div
            role="alert"
            className={cn(
              AUTH_ERROR_BOX_CLASS,
              'mb-4 flex-col items-start gap-1.5 animate-in fade-in duration-150 motion-reduce:animate-none',
            )}
          >
            <div className="flex items-center gap-2">
              <AlertCircle
                className="w-4 h-4 shrink-0 text-[#e5484d]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <span data-testid="auth-expired-banner">{authExpiredMessage}</span>
            </div>
            {restoredDraft && (
              <p
                data-testid="auth-expired-draft"
                className="text-xs text-[#a1a1a6] line-clamp-2 break-words pl-6"
              >
                Saved draft: {restoredDraft}
              </p>
            )}
          </div>
        )}

        {/* Inline Error Alert */}
        <Collapse open={!!error}>
          <div
            id={errorAlertId}
            role="alert"
            aria-live="assertive"
            className={cn(
              AUTH_ERROR_BOX_CLASS,
              'animate-in fade-in duration-150 motion-reduce:animate-none',
            )}
          >
            <AlertCircle
              className="w-4 h-4 shrink-0 text-[#e5484d]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <span>{error}</span>
          </div>
        </Collapse>

        {/* Sign In Form */}
        <form onSubmit={handleSubmit} noValidate className="space-y-4">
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
              disabled={isLoading}
              aria-invalid={isEmailInvalid}
              aria-describedby={isEmailInvalid && error ? errorAlertId : undefined}
              className={AUTH_INPUT_CLASS}
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-xs font-medium text-[#a1a1a6] mb-1.5">
              Password
            </label>
            <div className="relative">
              <input
                ref={passwordRef}
                id="password"
                name="password"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  clearError();
                }}
                placeholder="••••••••"
                disabled={isLoading}
                aria-invalid={isPasswordInvalid}
                aria-describedby={isPasswordInvalid && error ? errorAlertId : undefined}
                className={AUTH_PASSWORD_INPUT_CLASS}
              />
              <button
                type="button"
                onClick={() => setShowPassword((prev) => !prev)}
                disabled={isLoading}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                aria-pressed={showPassword}
                className="absolute right-0 top-0 w-11 h-11 min-w-[44px] min-h-[44px] flex items-center justify-center rounded-[6px] text-[#888888] hover:text-white transition-colors duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
              >
                {showPassword ? (
                  <EyeOff className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
                ) : (
                  <Eye className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
                )}
              </button>
            </div>
          </div>

          <button type="submit" disabled={isLoading} className={cn(AUTH_PRIMARY_BTN_CLASS, 'mt-2')}>
            {isLoading ? (
              <>
                <Loader2
                  className="w-4 h-4 animate-spin motion-reduce:animate-none"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>Signing in</span>
              </>
            ) : (
              <span>Sign in</span>
            )}
          </button>
        </form>

        <SocialAuthButtons disabled={isLoading} />

        <p className="mt-5 text-center text-sm text-[#888888]">
          New to WikiMe?{' '}
          <Link href="/signup" className={AUTH_INLINE_LINK_CLASS}>
            Create an account
          </Link>
        </p>

        <AuthCardFooter />
      </div>
    </AuthCard>
  );
}
