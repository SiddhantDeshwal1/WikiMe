'use client';

import { Collapse } from '@/components/motion/Collapse';

import React, { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { AlertCircle, ArrowLeft, CheckCircle2, Loader2, RotateCw } from 'lucide-react';
import { ApiError, resendSignupOtp, verifySignupOtp } from '@/lib/apiClient';

const OTP_LENGTH = 6;
const EMPTY_DIGITS = ['', '', '', '', '', ''];

type OtpErrorKind =
  'invalid' | 'expired' | 'max_attempts' | 'duplicate_email' | 'incomplete' | 'general' | null;

export interface OtpVerificationFormProps {
  email: string;
  initialCooldownSeconds?: number;
  onBackToSignup: () => void;
  onVerified?: () => void;
}

export function OtpVerificationForm({
  email,
  initialCooldownSeconds = 60,
  onBackToSignup,
  onVerified,
}: OtpVerificationFormProps) {
  const router = useRouter();
  const [digits, setDigits] = useState<string[]>(() => [...EMPTY_DIGITS]);
  const [cooldown, setCooldown] = useState<number>(() =>
    Math.max(0, Math.ceil(initialCooldownSeconds)),
  );
  const [isVerifying, setIsVerifying] = useState(false);
  const [isResending, setIsResending] = useState(false);
  const [isLockedOut, setIsLockedOut] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorKind, setErrorKind] = useState<OtpErrorKind>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const inputRefs = useRef<Array<HTMLInputElement | null>>([]);
  const errorAlertId = 'otp-verification-error';
  const isCoolingDown = cooldown > 0;

  useEffect(() => {
    inputRefs.current[0]?.focus();
  }, []);

  useEffect(() => {
    if (!isCoolingDown) return;

    const intervalId = window.setInterval(() => {
      setCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);

    return () => {
      window.clearInterval(intervalId);
    };
  }, [isCoolingDown]);

  const clearTransientFeedback = () => {
    if (error && !isLockedOut) {
      setError(null);
      setErrorKind(null);
    }
    if (statusMessage) {
      setStatusMessage(null);
    }
  };

  const submitVerification = async (codeToVerify: string) => {
    if (isVerifying || isLockedOut) return;

    if (codeToVerify.length < OTP_LENGTH || !/^\d{6}$/.test(codeToVerify)) {
      setStatusMessage(null);
      setError('Please enter all 6 digits of your verification code.');
      setErrorKind('incomplete');
      const firstEmptyIdx = digits.findIndex((d) => !d);
      if (firstEmptyIdx >= 0) {
        inputRefs.current[firstEmptyIdx]?.focus();
      }
      return;
    }

    setIsVerifying(true);
    setError(null);
    setErrorKind(null);
    setStatusMessage(null);

    try {
      await verifySignupOtp(email, codeToVerify);
      if (onVerified) {
        onVerified();
      } else {
        router.replace('/chat');
      }
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === 'EMAIL_ALREADY_EXISTS' || err.status === 409) {
          setError(err.message || 'An account with this email already exists.');
          setErrorKind('duplicate_email');
        } else if (err.code === 'OTP_MAX_ATTEMPTS' || err.status === 423) {
          setIsLockedOut(true);
          if (typeof err.retryAfter === 'number' && err.retryAfter > 0) {
            setCooldown(Math.ceil(err.retryAfter));
          }
          const base = err.message || 'Too many incorrect verification attempts.';
          const prompt = /resend|new code/i.test(base)
            ? base
            : `${base} Click Resend code below to request a new code.`;
          setError(prompt);
          setErrorKind('max_attempts');
        } else if (err.code === 'OTP_EXPIRED' || err.status === 410) {
          setCooldown(0);
          const base = err.message || 'This verification code has expired.';
          const prompt = /resend|new code/i.test(base)
            ? base
            : `${base} Click Resend code below to get a new 6-digit code.`;
          setError(prompt);
          setErrorKind('expired');
        } else if (err.code === 'OTP_INVALID' || err.status === 400 || err.status === 401) {
          if (typeof err.attemptsRemaining === 'number' && err.attemptsRemaining <= 0) {
            setIsLockedOut(true);
            setError(
              'No verification attempts remaining for this code. Click Resend code below to request a new code.',
            );
            setErrorKind('max_attempts');
          } else {
            const base = err.message || 'Invalid verification code.';
            const attemptsSuffix =
              typeof err.attemptsRemaining === 'number' && !/attempt/i.test(base)
                ? ` ${err.attemptsRemaining} ${
                    err.attemptsRemaining === 1 ? 'attempt' : 'attempts'
                  } remaining.`
                : '';
            setError(`${base}${attemptsSuffix}`);
            setErrorKind('invalid');
          }
        } else {
          setError(err.message || 'Unable to verify code right now. Please try again.');
          setErrorKind('general');
        }
      } else {
        setError(
          'Unable to reach the authentication service. Please check your connection and try again.',
        );
        setErrorKind('general');
      }
    } finally {
      setIsVerifying(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitVerification(digits.join(''));
  };

  const handleSlotChange = (index: number, rawValue: string) => {
    if (isVerifying || isLockedOut) return;
    clearTransientFeedback();

    const cleaned = rawValue.replace(/\D/g, '');
    if (cleaned.length === 0) {
      const next = [...digits];
      next[index] = '';
      setDigits(next);
      return;
    }

    if (cleaned.length === 1) {
      const next = [...digits];
      next[index] = cleaned;
      setDigits(next);
      if (index < OTP_LENGTH - 1) {
        inputRefs.current[index + 1]?.focus();
      }
      return;
    }

    // Single new digit typed into an already-occupied slot
    if (digits[index] && cleaned.length === 2) {
      const replacement = cleaned[0] === digits[index] ? cleaned[1] : cleaned[0];
      const next = [...digits];
      next[index] = replacement;
      setDigits(next);
      if (index < OTP_LENGTH - 1) {
        inputRefs.current[index + 1]?.focus();
      }
      return;
    }

    // Multi-digit autofill (e.g., mobile one-time-code)
    const startIndex = cleaned.length >= OTP_LENGTH ? 0 : index;
    const slice = cleaned.slice(0, OTP_LENGTH - startIndex);
    const next = [...digits];
    for (let i = 0; i < slice.length; i += 1) {
      next[startIndex + i] = slice[i];
    }
    setDigits(next);
    const lastFilled = Math.min(OTP_LENGTH - 1, startIndex + slice.length - 1);
    inputRefs.current[lastFilled]?.focus();
  };

  const handleSlotKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Backspace') {
      e.preventDefault();
      if (isVerifying || isLockedOut) return;
      clearTransientFeedback();

      if (digits[index]) {
        const next = [...digits];
        next[index] = '';
        setDigits(next);
      } else if (index > 0) {
        const next = [...digits];
        next[index - 1] = '';
        setDigits(next);
        inputRefs.current[index - 1]?.focus();
      }
      return;
    }

    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      if (index > 0) {
        inputRefs.current[index - 1]?.focus();
      }
      return;
    }

    if (e.key === 'ArrowRight') {
      e.preventDefault();
      if (index < OTP_LENGTH - 1) {
        inputRefs.current[index + 1]?.focus();
      }
      return;
    }

    if (e.key === 'Enter') {
      e.preventDefault();
      if (digits.every((d) => d.length === 1) && !isVerifying && !isLockedOut) {
        void submitVerification(digits.join(''));
      }
    }
  };

  const handleSlotPaste = (e: React.ClipboardEvent<HTMLInputElement>) => {
    e.preventDefault();
    if (isVerifying || isLockedOut) return;

    const clipboardText = e.clipboardData?.getData('text') ?? '';
    const extracted = clipboardText.replace(/\D/g, '').slice(0, OTP_LENGTH);
    if (!extracted) return;

    clearTransientFeedback();
    const next = [...EMPTY_DIGITS];
    for (let i = 0; i < extracted.length; i += 1) {
      next[i] = extracted[i];
    }
    setDigits(next);

    const lastFilledIndex = Math.min(OTP_LENGTH - 1, extracted.length - 1);
    inputRefs.current[lastFilledIndex]?.focus();
  };

  const handleResend = async () => {
    if (cooldown > 0 || isResending || isVerifying) return;

    setIsResending(true);
    setError(null);
    setErrorKind(null);
    setStatusMessage(null);

    try {
      const challenge = await resendSignupOtp(email);
      setDigits([...EMPTY_DIGITS]);
      setIsLockedOut(false);
      setCooldown(Math.max(0, Math.ceil(challenge.resend_cooldown_seconds ?? 60)));
      setStatusMessage('Sent a new 6-digit code.');
      window.requestAnimationFrame(() => {
        inputRefs.current[0]?.focus();
      });
    } catch (err) {
      if (err instanceof ApiError) {
        if (typeof err.retryAfter === 'number' && err.retryAfter > 0) {
          setCooldown(Math.ceil(err.retryAfter));
        }
        if (err.code === 'EMAIL_ALREADY_EXISTS' || err.status === 409) {
          setError(err.message || 'An account with this email already exists.');
          setErrorKind('duplicate_email');
        } else {
          setError(err.message || 'Unable to resend verification code right now.');
          setErrorKind('general');
        }
      } else {
        setError('Unable to reach the authentication service. Please check your connection.');
        setErrorKind('general');
      }
    } finally {
      setIsResending(false);
    }
  };

  const markSlotsInvalid = errorKind === 'invalid' || errorKind === 'incomplete';

  return (
    <div className="wm-feedback w-full max-w-md bg-[var(--bg-card,#19191B)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] rounded-2xl p-6 sm:p-8">
      <div className="flex flex-col items-center text-center mb-6">
        <p className="mb-2 font-mono text-xs tabular-nums text-[var(--text-muted,#85858B)]">
          Step 2 of 2
        </p>
        <h1 className="text-xl font-medium text-[var(--text-primary,#EDEDED)]">
          Verify your email
        </h1>
        <p className="text-sm text-[var(--text-secondary,#A1A1A6)] mt-2 leading-relaxed">
          We sent a 6-digit verification code to{' '}
          <span className="font-medium text-[var(--text-primary,#EDEDED)] break-all">{email}</span>
        </p>
        <button
          type="button"
          onClick={onBackToSignup}
          disabled={isVerifying || isResending}
          className="mt-3 inline-flex items-center gap-2 text-xs font-medium text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] transition-[color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] rounded-sm disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <ArrowLeft className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          <span>Use a different email</span>
        </button>
      </div>

      <Collapse open={!!statusMessage}>
        <div
          role="status"
          aria-live="polite"
          className="mb-5 p-3 rounded-lg bg-[var(--semantic-positive-soft,rgba(76,195,138,0.12))] border border-[var(--semantic-positive-border,rgba(76,195,138,0.28))] text-[var(--semantic-positive,#4CC38A)] text-xs leading-4 flex items-start gap-2 animate-in fade-in duration-150 motion-reduce:animate-none"
        >
          <CheckCircle2
            className="w-4 h-4 shrink-0 text-[var(--semantic-positive,#4CC38A)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>{statusMessage}</span>
        </div>
      </Collapse>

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

      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        <div
          role="group"
          aria-label="6-digit verification code"
          className="grid grid-cols-6 gap-2 sm:gap-3 w-full"
        >
          {digits.map((digit, index) => (
            <input
              key={index}
              ref={(el) => {
                inputRefs.current[index] = el;
              }}
              type="text"
              inputMode="numeric"
              pattern="[0-9]*"
              autoComplete={index === 0 ? 'one-time-code' : 'off'}
              aria-label={`Digit ${index + 1} of 6`}
              aria-invalid={markSlotsInvalid}
              aria-describedby={error ? errorAlertId : undefined}
              value={digit}
              disabled={isVerifying || isLockedOut}
              onChange={(e) => handleSlotChange(index, e.target.value)}
              onKeyDown={(e) => handleSlotKeyDown(index, e)}
              onPaste={handleSlotPaste}
              onFocus={(e) => e.currentTarget.select()}
              className="w-full min-w-0 h-12 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-primary,#EDEDED)] font-mono tabular-nums text-lg font-medium text-center caret-[var(--accent,#4B83F2)] focus:border-[var(--border-strong,rgba(237,237,237,0.14))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] aria-[invalid=true]:border-[var(--semantic-negative,#E5484D)] transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed"
            />
          ))}
        </div>

        <button
          type="submit"
          disabled={isVerifying || isLockedOut}
          className="w-full h-11 rounded-lg bg-[var(--btn-primary-bg,#EDEDED)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] text-[var(--btn-primary-ink,#141415)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] font-medium text-sm transition-[color,background-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#19191B)] disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {isVerifying ? (
            <>
              <Loader2
                className="w-4 h-4 animate-spin motion-reduce:animate-none"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>Verifying</span>
            </>
          ) : (
            <span>Verify email</span>
          )}
        </button>
      </form>

      <div className="mt-5 flex items-center justify-center">
        <button
          type="button"
          onClick={handleResend}
          disabled={cooldown > 0 || isResending || isVerifying}
          className="inline-flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] hover:bg-[var(--bg-raised,#232325)] transition-[color,background-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] disabled:opacity-60 disabled:hover:bg-transparent disabled:hover:text-[var(--text-secondary,#A1A1A6)] disabled:cursor-not-allowed"
        >
          {isResending ? (
            <>
              <Loader2
                className="w-4 h-4 animate-spin motion-reduce:animate-none"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>Sending new code</span>
            </>
          ) : cooldown > 0 ? (
            <span>
              Resend code in <span className="font-mono tabular-nums">{cooldown}s</span>
            </span>
          ) : (
            <>
              <RotateCw className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span>Resend code</span>
            </>
          )}
        </button>
      </div>
    </div>
  );
}
