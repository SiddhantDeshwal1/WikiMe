'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { AlertCircle, ArrowRight, Loader2, Eye, EyeOff } from 'lucide-react';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { loginWithPassword, ApiError } from '@/lib/apiClient';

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
      return false;
    }
    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (!emailRegex.test(trimmedEmail)) {
      setError('Please enter a valid email address.');
      setErrorField('email');
      return false;
    }
    if (!password) {
      setError('Password is required.');
      setErrorField('password');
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
    <div className="w-full max-w-md bg-[#19191B] border border-[#EDEDED]/[0.08] rounded-2xl p-6 sm:p-8">
      {/* Header */}
      <div className="flex flex-col items-center text-center mb-6">
        <WikiMeMark size={20} className="text-[#EDEDED] mb-3" />
        <h1 className="text-[20px] sm:text-[22px] font-medium text-[#EDEDED]">Sign in to WikiMe</h1>
        <p className="text-sm text-[#A1A1A6] mt-1">Access your saved knowledge and recall index</p>
      </div>

      <SocialAuthButtons disabled={isLoading} />

      {/* Inline Error Alert */}
      {error && (
        <div
          id={errorAlertId}
          role="alert"
          aria-live="assertive"
          className="mb-5 p-3 rounded-lg bg-[#E5484D]/10 border border-[#E5484D]/30 text-[#E5484D] text-xs flex items-start gap-2.5 animate-in fade-in duration-150"
        >
          <AlertCircle
            className="w-4 h-4 shrink-0 text-[#E5484D] mt-0.5"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>{error}</span>
        </div>
      )}

      {/* Sign In Form */}
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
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
            className="w-full h-11 px-3.5 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-[#EDEDED] text-sm placeholder:text-[#85858B] focus:border-[#EDEDED]/[0.14] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 aria-[invalid=true]:border-[#E5484D]/70 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50 disabled:cursor-not-allowed"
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
              className="w-full h-11 pl-3.5 pr-11 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-[#EDEDED] text-sm placeholder:text-[#85858B] focus:border-[#EDEDED]/[0.14] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 aria-[invalid=true]:border-[#E5484D]/70 transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50 disabled:cursor-not-allowed"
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
              <span>Signing in...</span>
            </>
          ) : (
            <>
              <span>Sign in</span>
              <ArrowRight className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </>
          )}
        </button>
      </form>

      <p className="mt-6 text-center text-xs text-[#A1A1A6]">
        New to WikiMe?{' '}
        <Link
          href="/signup"
          className="font-medium text-[#EDEDED] underline underline-offset-4 decoration-[#EDEDED]/30 hover:decoration-[#EDEDED] transition-[color,text-decoration-color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 rounded-sm"
        >
          Create an account
        </Link>
      </p>
    </div>
  );
}
