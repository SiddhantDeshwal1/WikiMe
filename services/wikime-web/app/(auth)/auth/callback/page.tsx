'use client';

import React, { Suspense, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { AlertCircle, ArrowLeft, Loader2 } from 'lucide-react';
import {
  AUTH_ERROR_BOX_CLASS,
  AUTH_PRIMARY_BTN_CLASS,
  AUTH_SECONDARY_BTN_CLASS,
  AuthCard,
  AuthCardFooter,
  AuthCardLogo,
} from '@/components/auth/AuthCard';
import { ApiError, exchangeOAuthCode } from '@/lib/apiClient';
import type { OAuthProviderType } from '@/lib/dtos';

type OAuthIntent = 'authenticate' | 'link';

interface OAuthErrorCopy {
  title: string;
  message: string;
}

function normalizeProvider(raw: string | null): OAuthProviderType | null {
  if (raw === 'google' || raw === 'github') {
    return raw;
  }
  return null;
}

function normalizeIntent(raw: string | null): OAuthIntent {
  return raw === 'link' ? 'link' : 'authenticate';
}

function getProviderDisplayName(provider: OAuthProviderType | null): string {
  if (provider === 'google') return 'Google';
  if (provider === 'github') return 'GitHub';
  return 'your provider';
}

function getOAuthErrorCopy(errorCode: string, provider: OAuthProviderType | null): OAuthErrorCopy {
  const providerName = getProviderDisplayName(provider);
  const sentenceProviderName = provider ? providerName : 'Your provider';
  const possessiveProviderName = provider ? providerName : 'provider';

  switch (errorCode.toLowerCase()) {
    case 'email_collision':
      return {
        title: 'Account already exists',
        message: `An account with this verified email already exists on WikiMe, and ${providerName} is not connected to it yet. Sign in with your existing method, then open your profile menu and select Connected accounts to link ${providerName}.`,
      };
    case 'oauth_access_denied':
      return {
        title: 'Authorization cancelled',
        message: `${sentenceProviderName} authorization was cancelled. No changes were made to your account.`,
      };
    case 'unverified_email':
      return {
        title: 'Verified email required',
        message: `Your ${possessiveProviderName} account needs a verified email address before it can be used with WikiMe.`,
      };
    case 'identity_already_linked':
      return {
        title: 'Account already linked',
        message: `That ${possessiveProviderName} account is already connected to another WikiMe user.`,
      };
    case 'provider_already_linked':
      return {
        title: 'Provider already connected',
        message: `Your WikiMe account already has a ${possessiveProviderName} connection.`,
      };
    case 'provider_unavailable':
      return {
        title: 'Provider unavailable',
        message: `${sentenceProviderName} sign-in is not configured on this environment yet. Try another sign-in method.`,
      };
    case 'account_inactive':
      return {
        title: 'Account inactive',
        message: 'This WikiMe account is currently inactive.',
      };
    case 'invalid_state':
    case 'invalid_exchange_code':
    default:
      return {
        title: 'Sign-in link expired',
        message: 'This sign-in session expired or is no longer valid. Please try again.',
      };
  }
}

function CallbackLoadingCard({
  intent,
  provider,
}: {
  intent: OAuthIntent;
  provider: OAuthProviderType | null;
}) {
  const providerName = getProviderDisplayName(provider);
  const heading = intent === 'link' ? 'Finishing connection' : 'Completing sign-in';
  const statusText =
    intent === 'link'
      ? provider
        ? `Connecting ${providerName} to your WikiMe account`
        : 'Connecting your account'
      : provider
        ? `Verifying your ${providerName} session`
        : 'Verifying your session';

  return (
    <AuthCard>
      <div className="wm-auth-content-in">
        <div className="flex flex-col items-center text-center">
          <AuthCardLogo />
          <h1 className="text-[22px] leading-tight font-semibold tracking-[-0.025em] text-white">
            {heading}
          </h1>
          <div
            role="status"
            aria-live="polite"
            className="mt-4 flex flex-col items-center gap-3 text-sm text-[#888888]"
          >
            <Loader2
              className="w-4 h-4 animate-spin motion-reduce:animate-none text-[#888888]"
              strokeWidth={1.5}
              aria-hidden="true"
            />
            <span>{statusText}</span>
          </div>
        </div>
        <AuthCardFooter />
      </div>
    </AuthCard>
  );
}

function OAuthCallbackContent() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const code = searchParams.get('code');
  const errorParam = searchParams.get('error');
  const provider = normalizeProvider(searchParams.get('provider'));
  const intent = normalizeIntent(searchParams.get('intent'));

  const [exchangeErrorCode, setExchangeErrorCode] = useState<string | null>(null);
  const exchangedCodeRef = useRef<string | null>(null);
  const isMountedRef = useRef(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (errorParam || !code) {
      return;
    }
    if (exchangedCodeRef.current === code) {
      return;
    }

    exchangedCodeRef.current = code;

    void exchangeOAuthCode(code)
      .then(() => {
        if (!isMountedRef.current) return;
        const target =
          intent === 'link' && (provider === 'google' || provider === 'github')
            ? `/chat?connected=${provider}`
            : '/chat';
        router.replace(target);
      })
      .catch((err: unknown) => {
        if (!isMountedRef.current) return;
        if (err instanceof ApiError && err.code) {
          setExchangeErrorCode(err.code);
        } else {
          setExchangeErrorCode('INVALID_EXCHANGE_CODE');
        }
      });
  }, [code, errorParam, intent, provider, router]);

  const activeErrorCode = errorParam || (!code ? 'INVALID_EXCHANGE_CODE' : exchangeErrorCode);

  if (!activeErrorCode) {
    return <CallbackLoadingCard intent={intent} provider={provider} />;
  }

  const errorCopy = getOAuthErrorCopy(activeErrorCode, provider);
  const isEmailCollision = activeErrorCode.toLowerCase() === 'email_collision';

  return (
    <AuthCard>
      <div className="wm-auth-content-in">
        <div className="flex flex-col items-center text-center mb-6">
          <AuthCardLogo />
          <h1 className="text-[22px] leading-tight font-semibold tracking-[-0.025em] text-white">
            {errorCopy.title}
          </h1>
          <p className="mt-1.5 text-sm text-[#888888]">
            {intent === 'link'
              ? 'Account connection did not complete.'
              : 'Authentication did not complete.'}
          </p>
        </div>

        <div role="alert" aria-live="assertive" className={AUTH_ERROR_BOX_CLASS}>
          <span className="flex h-4 items-center shrink-0" aria-hidden="true">
            <AlertCircle className="w-4 h-4 text-[#e5484d]" strokeWidth={1.5} />
          </span>
          <span>{errorCopy.message}</span>
        </div>

        <div className="flex flex-col gap-3">
          {intent === 'link' ? (
            <>
              <Link href="/chat" className={AUTH_PRIMARY_BTN_CLASS}>
                <ArrowLeft className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
                <span>Return to workspace</span>
              </Link>
              <Link href="/login" className={AUTH_SECONDARY_BTN_CLASS}>
                <span>Sign in</span>
              </Link>
            </>
          ) : (
            <>
              <Link href="/login" className={AUTH_PRIMARY_BTN_CLASS}>
                <span>
                  {isEmailCollision ? 'Sign in with existing account' : 'Back to sign in'}
                </span>
              </Link>
              <Link href="/signup" className={AUTH_SECONDARY_BTN_CLASS}>
                <span>Create an account</span>
              </Link>
            </>
          )}
        </div>

        <AuthCardFooter />
      </div>
    </AuthCard>
  );
}

export default function OAuthCallbackPage() {
  return (
    <Suspense fallback={<CallbackLoadingCard intent="authenticate" provider={null} />}>
      <OAuthCallbackContent />
    </Suspense>
  );
}
