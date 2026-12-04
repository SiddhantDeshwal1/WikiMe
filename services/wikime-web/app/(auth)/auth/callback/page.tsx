'use client';

import React, { Suspense, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { AlertCircle, ArrowLeft, ArrowRight, Loader2 } from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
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
  const heading = intent === 'link' ? 'Finishing connection...' : 'Completing sign-in...';
  const statusText =
    intent === 'link'
      ? provider
        ? `Connecting ${providerName} to your WikiMe account...`
        : 'Connecting your account...'
      : provider
        ? `Verifying your ${providerName} session...`
        : 'Verifying your authentication session...';

  return (
    <div className="w-full max-w-md bg-[#19191B] border border-[#EDEDED]/[0.08] rounded-2xl p-6 sm:p-8">
      <div className="flex flex-col items-center text-center">
        <WikiMeMark size={20} className="text-[#EDEDED] mb-3" />
        <h1 className="text-[20px] sm:text-[22px] font-medium text-[#EDEDED]">{heading}</h1>
        <div
          role="status"
          aria-live="polite"
          className="mt-5 flex flex-col items-center gap-3 text-sm text-[#A1A1A6]"
        >
          <Loader2
            className="w-5 h-5 animate-spin text-[#A1A1A6]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>{statusText}</span>
        </div>
      </div>
    </div>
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
    <div className="w-full max-w-md bg-[#19191B] border border-[#EDEDED]/[0.08] rounded-2xl p-6 sm:p-8">
      <div className="flex flex-col items-center text-center mb-6">
        <WikiMeMark size={20} className="text-[#EDEDED] mb-3" />
        <h1 className="text-[20px] sm:text-[22px] font-medium text-[#EDEDED]">{errorCopy.title}</h1>
      </div>

      <div
        role="alert"
        aria-live="assertive"
        className="p-3.5 rounded-lg bg-[#E5484D]/10 border border-[#E5484D]/30 text-[#F26B70] text-sm leading-relaxed flex items-start gap-2.5 animate-in fade-in duration-150"
      >
        <AlertCircle
          className="w-4 h-4 shrink-0 text-[#E5484D] mt-0.5"
          strokeWidth={1.5}
          aria-hidden="true"
        />
        <span>{errorCopy.message}</span>
      </div>

      <div className="mt-6 flex flex-col gap-2.5">
        {intent === 'link' ? (
          <>
            <Link
              href="/chat"
              className="w-full h-11 px-4 rounded-lg bg-[#EDEDED] text-[#141415] font-medium text-sm hover:bg-[#D6D6D8] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 flex items-center justify-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#19191B]"
            >
              <ArrowLeft className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span>Return to workspace</span>
            </Link>
            <Link
              href="/login"
              className="w-full h-11 px-4 rounded-lg bg-[#232325] hover:bg-[#2C2C2F] border border-[#EDEDED]/[0.08] hover:border-[#EDEDED]/[0.14] text-[#EDEDED] font-medium text-sm transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 flex items-center justify-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#19191B]"
            >
              <span>Sign in</span>
            </Link>
          </>
        ) : (
          <>
            <Link
              href="/login"
              className="w-full h-11 px-4 rounded-lg bg-[#EDEDED] text-[#141415] font-medium text-sm hover:bg-[#D6D6D8] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 flex items-center justify-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#19191B]"
            >
              <span>{isEmailCollision ? 'Sign in with existing account' : 'Back to sign in'}</span>
              <ArrowRight className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </Link>
            <Link
              href="/signup"
              className="w-full h-11 px-4 rounded-lg bg-[#232325] hover:bg-[#2C2C2F] border border-[#EDEDED]/[0.08] hover:border-[#EDEDED]/[0.14] text-[#EDEDED] font-medium text-sm transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 flex items-center justify-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#19191B]"
            >
              <span>Create an account</span>
            </Link>
          </>
        )}
      </div>
    </div>
  );
}

export default function OAuthCallbackPage() {
  return (
    <Suspense fallback={<CallbackLoadingCard intent="authenticate" provider={null} />}>
      <OAuthCallbackContent />
    </Suspense>
  );
}
