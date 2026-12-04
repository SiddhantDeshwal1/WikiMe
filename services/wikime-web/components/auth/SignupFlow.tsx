'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import { AlertCircle, ArrowRight, Eye, EyeOff, Loader2 } from 'lucide-react';
import { OtpVerificationForm } from '@/components/auth/OtpVerificationForm';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { ApiError, startEmailSignup } from '@/lib/apiClient';
import type { SignupChallengeResponseDTO } from '@/lib/dtos';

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
  const [error, setError] = useState<string | null>(null);
  const [errorField, setErrorField] = useState<SignupErrorField>(null);
  const [errorKind, setErrorKind] = useState<SignupErrorKind>(null);
  const [challenge, setChallenge] = useState<SignupChallengeResponseDTO | null>(null);

  const errorAlertId = 'signup-form-error';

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
    if (isLoading || !validateDetails()) return;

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

  return (
    <div className="w-full max-w-md bg-[#19191B] border border-[#EDEDED]/[0.08] rounded-2xl p-6 sm:p-8">
      <div className="flex flex-col items-center text-center mb-6">
        <WikiMeMark size={20} className="text-[#EDEDED] mb-3" />
        <h1 className="text-[20px] sm:text-[22px] font-medium text-[#EDEDED]">
          Create your WikiMe account
        </h1>
        <p className="text-sm text-[#A1A1A6] mt-1">
          Start your personal knowledge and recall index
        </p>
      </div>

      <SocialAuthButtons disabled={isLoading} />

      {error && (
        <div
          id={errorAlertId}
          role="alert"
          aria-live="assertive"
          className="mb-5 p-3 rounded-lg bg-[#E5484D]/10 border border-[#E5484D]/30 text-[#F26B70] text-xs flex items-start gap-2.5 animate-in fade-in duration-150"
        >
          <AlertCircle
            className="w-4 h-4 shrink-0 text-[#E5484D] mt-0.5"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <div className="space-y-1">
            <p>{error}</p>
            {errorKind === 'duplicate_email' && (
              <p>
                <Link
                  href="/login"
                  className="font-medium text-[#EDEDED] underline underline-offset-4 decoration-[#EDEDED]/40 hover:decoration-[#EDEDED] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 rounded-sm"
                >
                  Sign in instead
                </Link>
              </p>
            )}
          </div>
        </div>
      )}

      <form onSubmit={handleStartSignup} noValidate className="space-y-4">
        <div>
          <label htmlFor="display-name" className="block text-xs font-medium text-[#A1A1A6] mb-1.5">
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
            disabled={isLoading}
            aria-invalid={isDisplayNameInvalid}
            aria-describedby={isDisplayNameInvalid && error ? errorAlertId : undefined}
            className="w-full h-11 px-3.5 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-[#EDEDED] text-sm placeholder:text-[#8E8E95] caret-[#E09F3E] focus:border-[#EDEDED]/[0.14] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 aria-[invalid=true]:border-[#E5484D]/70 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50 disabled:cursor-not-allowed"
          />
        </div>

        <div>
          <label htmlFor="email" className="block text-xs font-medium text-[#A1A1A6] mb-1.5">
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
            disabled={isLoading}
            aria-invalid={isEmailInvalid}
            aria-describedby={isEmailInvalid && error ? errorAlertId : undefined}
            className="w-full h-11 px-3.5 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-[#EDEDED] text-sm placeholder:text-[#8E8E95] caret-[#E09F3E] focus:border-[#EDEDED]/[0.14] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 aria-[invalid=true]:border-[#E5484D]/70 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50 disabled:cursor-not-allowed"
          />
        </div>

        <div>
          <label htmlFor="password" className="block text-xs font-medium text-[#A1A1A6] mb-1.5">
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
              disabled={isLoading}
              aria-invalid={isPasswordInvalid}
              aria-describedby={isPasswordInvalid && error ? errorAlertId : undefined}
              className="w-full h-11 pl-3.5 pr-11 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-[#EDEDED] text-sm placeholder:text-[#8E8E95] caret-[#E09F3E] focus:border-[#EDEDED]/[0.14] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 aria-[invalid=true]:border-[#E5484D]/70 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50 disabled:cursor-not-allowed"
            />
            <button
              type="button"
              onClick={() => setShowPassword((prev) => !prev)}
              disabled={isLoading}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              aria-pressed={showPassword}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1.5 rounded-md text-[#85858B] hover:text-[#EDEDED] hover:bg-[#2C2C2F] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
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
          disabled={isLoading}
          className="w-full h-11 rounded-lg bg-[#EDEDED] text-[#141415] font-medium text-sm hover:bg-[#D6D6D8] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#19191B] disabled:opacity-50 disabled:cursor-not-allowed mt-2"
        >
          {isLoading ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" strokeWidth={1.5} aria-hidden="true" />
              <span>Sending verification code...</span>
            </>
          ) : (
            <>
              <span>Create account</span>
              <ArrowRight className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </>
          )}
        </button>
      </form>

      <p className="mt-6 text-center text-xs text-[#A1A1A6]">
        Already have an account?{' '}
        <Link
          href="/login"
          className="font-medium text-[#EDEDED] underline underline-offset-4 decoration-[#EDEDED]/30 hover:decoration-[#EDEDED] transition-[color,text-decoration-color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 rounded-sm"
        >
          Sign in
        </Link>
      </p>
    </div>
  );
}
