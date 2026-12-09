'use client';

import React, { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { DEFAULT_AUTH_CAPABILITIES, fetchAuthCapabilities } from '@/lib/apiClient';
import { getOAuthStartUrl } from '@/lib/constants';
import type { AuthCapabilitiesDTO, OAuthProviderType } from '@/lib/dtos';

export function navigateToUrl(url: string): void {
  if (typeof window !== 'undefined') {
    window.location.assign(url);
  }
}

export interface SocialAuthButtonsProps {
  disabled?: boolean;
  onNavigate?: (url: string) => void;
  capabilities?: AuthCapabilitiesDTO;
  onCapabilitiesLoaded?: (capabilities: AuthCapabilitiesDTO) => void;
}

function GoogleMark() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className="w-4 h-4 shrink-0"
    >
      <path
        d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09Z"
        fill="#4285F4"
      />
      <path
        d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23Z"
        fill="#34A853"
      />
      <path
        d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18A10.996 10.996 0 0 0 1 12c0 1.78.43 3.45 1.18 4.93l3.66-2.84Z"
        fill="#FBBC05"
      />
      <path
        d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53Z"
        fill="#EA4335"
      />
    </svg>
  );
}

function GitHubMark() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      className="w-4 h-4 shrink-0 text-[var(--text-primary,#EDEDED)]"
    >
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M12 1.5C6.2 1.5 1.5 6.2 1.5 12c0 4.64 3.01 8.57 7.18 9.96.53.1.72-.23.72-.51 0-.25-.01-1.08-.01-1.96-2.92.63-3.54-1.24-3.54-1.24-.48-1.21-1.17-1.53-1.17-1.53-.95-.65.07-.64.07-.64 1.05.08 1.61 1.08 1.61 1.08.94 1.6 2.45 1.14 3.05.87.09-.68.37-1.14.67-1.4-2.33-.27-4.78-1.16-4.78-5.18 0-1.14.41-2.08 1.08-2.81-.11-.27-.47-1.34.1-2.79 0 0 .88-.28 2.88 1.07a10.02 10.02 0 0 1 5.25 0c2-1.35 2.88-1.07 2.88-1.07.57 1.45.21 2.52.1 2.79.67.73 1.08 1.67 1.08 2.81 0 4.03-2.46 4.91-4.8 5.17.38.33.71.97.71 1.96 0 1.42-.01 2.56-.01 2.91 0 .28.19.61.73.51A10.506 10.506 0 0 0 22.5 12c0-5.8-4.7-10.5-10.5-10.5Z"
      />
    </svg>
  );
}

export function SocialAuthButtons({
  disabled = false,
  onNavigate,
  capabilities: controlledCapabilities,
  onCapabilitiesLoaded,
}: SocialAuthButtonsProps) {
  const [activeProvider, setActiveProvider] = useState<OAuthProviderType | null>(null);
  const [fetchedCapabilities, setFetchedCapabilities] = useState<AuthCapabilitiesDTO>(
    controlledCapabilities ?? DEFAULT_AUTH_CAPABILITIES,
  );

  useEffect(() => {
    if (controlledCapabilities) {
      setFetchedCapabilities(controlledCapabilities);
      onCapabilitiesLoaded?.(controlledCapabilities);
      return;
    }

    let cancelled = false;

    void fetchAuthCapabilities().then((caps) => {
      if (cancelled) return;
      setFetchedCapabilities(caps);
      onCapabilitiesLoaded?.(caps);
    });

    return () => {
      cancelled = true;
    };
  }, [controlledCapabilities, onCapabilitiesLoaded]);

  const capabilities = controlledCapabilities ?? fetchedCapabilities;
  const googleEnabled = capabilities.oauth.google.enabled;
  const githubEnabled = capabilities.oauth.github.enabled;
  const isBusy = disabled || activeProvider !== null;

  const handleSelectProvider = (provider: OAuthProviderType) => {
    const providerEnabled = provider === 'google' ? googleEnabled : githubEnabled;
    if (isBusy || !providerEnabled) return;
    setActiveProvider(provider);
    const targetUrl = getOAuthStartUrl(provider);
    if (onNavigate) {
      onNavigate(targetUrl);
    } else {
      navigateToUrl(targetUrl);
    }
  };

  return (
    <div>
      <div className="flex flex-col gap-3">
        <div>
          <button
            type="button"
            onClick={() => handleSelectProvider('google')}
            disabled={isBusy || !googleEnabled}
            aria-busy={activeProvider === 'google'}
            aria-describedby={!googleEnabled ? 'oauth-google-unavailable' : undefined}
            className="w-full h-11 px-4 rounded-lg bg-[var(--bg-raised,#232325)] hover:bg-[var(--bg-hover,#2B2B2E)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] text-[var(--text-primary,#EDEDED)] font-medium text-sm flex items-center justify-center gap-2 cursor-pointer transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#19191B)] disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {activeProvider === 'google' ? (
              <Loader2
                className="w-4 h-4 animate-spin motion-reduce:animate-none text-[var(--text-secondary,#A1A1A6)] shrink-0"
                strokeWidth={1.5}
                aria-hidden="true"
              />
            ) : (
              <GoogleMark />
            )}
            <span>Continue with Google</span>
          </button>
          {!googleEnabled && (
            <p
              id="oauth-google-unavailable"
              className="mt-2 text-center text-xs text-[var(--text-muted,#85858B)]"
            >
              Google sign-in is not enabled in this environment.
            </p>
          )}
        </div>

        <div>
          <button
            type="button"
            onClick={() => handleSelectProvider('github')}
            disabled={isBusy || !githubEnabled}
            aria-busy={activeProvider === 'github'}
            aria-describedby={!githubEnabled ? 'oauth-github-unavailable' : undefined}
            className="w-full h-11 px-4 rounded-lg bg-[var(--bg-raised,#232325)] hover:bg-[var(--bg-hover,#2B2B2E)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] text-[var(--text-primary,#EDEDED)] font-medium text-sm flex items-center justify-center gap-2 cursor-pointer transition-[color,background-color,border-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-card,#19191B)] disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {activeProvider === 'github' ? (
              <Loader2
                className="w-4 h-4 animate-spin motion-reduce:animate-none text-[var(--text-secondary,#A1A1A6)] shrink-0"
                strokeWidth={1.5}
                aria-hidden="true"
              />
            ) : (
              <GitHubMark />
            )}
            <span>Continue with GitHub</span>
          </button>
          {!githubEnabled && (
            <p
              id="oauth-github-unavailable"
              className="mt-2 text-center text-xs text-[var(--text-muted,#85858B)]"
            >
              GitHub sign-in is not enabled in this environment.
            </p>
          )}
        </div>
      </div>

      <div className="relative my-5 flex items-center" role="separator">
        <div className="grow border-t border-[var(--border-hairline,rgba(237,237,237,0.08))]" />
        <span className="mx-3 shrink-0 text-xs text-[var(--text-muted,#85858B)] select-none">
          or continue with email
        </span>
        <div className="grow border-t border-[var(--border-hairline,rgba(237,237,237,0.08))]" />
      </div>
    </div>
  );
}
