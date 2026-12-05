'use client';

import React, { useCallback, useEffect, useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { AlertCircle, Loader2, Mail, RotateCcw, X } from 'lucide-react';
import type {
  AuthIdentitiesResponseDTO,
  ConnectedIdentityDTO,
  OAuthProviderType,
} from '@/lib/dtos';
import {
  ApiError,
  fetchConnectedIdentities,
  startOAuthProviderLink,
  unlinkOAuthProvider,
} from '@/lib/apiClient';
import { cn } from '@/lib/utils';

export interface ConnectedAccountsModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onNavigate?: (url: string) => void;
}

const OAUTH_PROVIDERS: readonly { id: OAuthProviderType; label: string }[] = [
  { id: 'google', label: 'Google' },
  { id: 'github', label: 'GitHub' },
];

function GoogleMark({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      className={cn('w-4 h-4 shrink-0', className)}
      aria-hidden="true"
      focusable="false"
    >
      <path
        fill="#4285F4"
        d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58v2.98h3.86c2.26-2.09 3.56-5.17 3.56-8.8Z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.86-2.98c-1.08.72-2.45 1.16-4.07 1.16-3.13 0-5.78-2.11-6.73-4.96H1.29v3.09C3.26 21.3 7.31 24 12 24Z"
      />
      <path
        fill="#FBBC05"
        d="M5.27 14.31c-.24-.72-.38-1.49-.38-2.31s.14-1.59.38-2.31V6.6H1.29C.47 8.24 0 10.06 0 12s.47 3.76 1.29 5.4l3.98-3.09Z"
      />
      <path
        fill="#EA4335"
        d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.7 1.29 6.6l3.98 3.09c.95-2.85 3.6-4.94 6.73-4.94Z"
      />
    </svg>
  );
}

function GitHubMark({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="currentColor"
      className={cn('w-4 h-4 shrink-0 text-[var(--text-primary,#F4F4F6)]', className)}
      aria-hidden="true"
      focusable="false"
    >
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M12 .5C5.65.5.5 5.66.5 12.03c0 5.1 3.3 9.42 7.88 10.95.58.1.79-.25.79-.56 0-.28-.01-1.02-.02-2-3.2.7-3.88-1.55-3.88-1.55-.52-1.34-1.28-1.69-1.28-1.69-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.2 1.77 1.2 1.03 1.77 2.7 1.26 3.36.96.1-.75.4-1.26.73-1.55-2.56-.29-5.25-1.28-5.25-5.72 0-1.26.45-2.3 1.19-3.11-.12-.29-.52-1.47.11-3.06 0 0 .97-.31 3.18 1.19a11.02 11.02 0 0 1 5.8 0c2.2-1.5 3.17-1.19 3.17-1.19.63 1.59.23 2.77.12 3.06.74.81 1.18 1.85 1.18 3.11 0 4.45-2.7 5.42-5.27 5.71.41.36.78 1.07.78 2.16 0 1.56-.01 2.82-.01 3.2 0 .31.21.67.8.56A11.54 11.54 0 0 0 23.5 12.03C23.5 5.66 18.35.5 12 .5Z"
      />
    </svg>
  );
}

function isAuthIdentitiesResponse(value: unknown): value is AuthIdentitiesResponseDTO {
  if (!value || typeof value !== 'object') return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.email === 'string' &&
    typeof record.has_password === 'boolean' &&
    Array.isArray(record.identities)
  );
}

function applyOptimisticUnlink(
  prev: AuthIdentitiesResponseDTO,
  removedProvider: OAuthProviderType,
): AuthIdentitiesResponseDTO {
  const remaining = prev.identities.filter((item) => item.provider !== removedProvider);
  const activeMethodCount = remaining.length + (prev.has_password ? 1 : 0);
  return {
    ...prev,
    identities: remaining.map((item) => ({
      ...item,
      can_unlink: activeMethodCount > 1,
    })),
  };
}

const defaultNavigate = (url: string) => {
  window.location.assign(url);
};

export function ConnectedAccountsModal({
  open,
  onOpenChange,
  onNavigate = defaultNavigate,
}: ConnectedAccountsModalProps) {
  const [identitiesData, setIdentitiesData] = useState<AuthIdentitiesResponseDTO | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState('');
  const [connectingProvider, setConnectingProvider] = useState<OAuthProviderType | null>(null);
  const [confirmingProvider, setConfirmingProvider] = useState<OAuthProviderType | null>(null);
  const [unlinkingProvider, setUnlinkingProvider] = useState<OAuthProviderType | null>(null);

  const loadIdentities = useCallback(async (isCancelled?: () => boolean) => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const response = await fetchConnectedIdentities();
      if (isCancelled?.()) return;
      setIdentitiesData(response);
    } catch (err) {
      if (isCancelled?.()) return;
      const message =
        err instanceof ApiError
          ? err.message
          : 'Unable to load connected accounts. Please try again.';
      setLoadError(message);
    } finally {
      if (!isCancelled?.()) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) return;

    let cancelled = false;
    setActionError(null);
    setStatusMessage('');
    setConfirmingProvider(null);
    setConnectingProvider(null);
    setUnlinkingProvider(null);

    void loadIdentities(() => cancelled);

    return () => {
      cancelled = true;
    };
  }, [open, loadIdentities]);

  const handleConnect = async (provider: OAuthProviderType, label: string) => {
    setActionError(null);
    setStatusMessage('');
    setConfirmingProvider(null);
    setConnectingProvider(provider);

    try {
      const res = await startOAuthProviderLink(provider);
      onNavigate(res.authorization_url);
    } catch (err) {
      const message =
        err instanceof ApiError ? err.message : `Unable to connect ${label}. Please try again.`;
      setActionError(message);
    } finally {
      setConnectingProvider(null);
    }
  };

  const handleConfirmUnlink = async (provider: OAuthProviderType, label: string) => {
    setActionError(null);
    setStatusMessage('');
    setUnlinkingProvider(provider);

    try {
      const result: unknown = await unlinkOAuthProvider(provider);
      setIdentitiesData((prev) => {
        if (isAuthIdentitiesResponse(result)) {
          return result;
        }
        return prev ? applyOptimisticUnlink(prev, provider) : prev;
      });
      setConfirmingProvider(null);
      setStatusMessage(`Disconnected ${label}.`);
    } catch (err) {
      const message =
        err instanceof ApiError ? err.message : `Unable to disconnect ${label}. Please try again.`;
      setActionError(message);
    } finally {
      setUnlinkingProvider(null);
    }
  };

  const isAnyActionInFlight = connectingProvider !== null || unlinkingProvider !== null;

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none" />
        <Dialog.Content
          className={cn(
            'fixed left-1/2 top-1/2 z-50 w-[calc(100vw-2rem)] max-w-[460px] -translate-x-1/2 -translate-y-1/2',
            'rounded-2xl border border-[var(--border-strong,rgba(255,255,255,0.16))] bg-[var(--bg-card,#0D0D10)] p-5 sm:p-6 text-[var(--text-primary,#F4F4F6)]',
            'shadow-[0_20px_48px_rgba(0,0,0,0.72)] selection:bg-[var(--accent-soft,rgba(59,130,246,0.14))] selection:text-[var(--text-primary,#F4F4F6)]',
            'focus:outline-none',
          )}
        >
          {/* Header */}
          <div className="flex items-start justify-between gap-4 pb-4 border-b border-[var(--border-hairline,rgba(255,255,255,0.09))]">
            <div className="min-w-0 space-y-1">
              <Dialog.Title className="text-base font-semibold tracking-[-0.01em] text-[var(--text-primary,#F4F4F6)]">
                Connected accounts
              </Dialog.Title>
              <Dialog.Description className="text-xs leading-relaxed text-[var(--text-secondary,#A1A1AA)]">
                Manage the sign-in methods linked to your WikiMe account.
              </Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <button
                type="button"
                aria-label="Close connected accounts"
                className={cn(
                  'rounded-lg p-1.5 text-[var(--text-muted,#7E7E88)] hover:bg-[var(--bg-raised,#16161B)] hover:text-[var(--text-primary,#F4F4F6)] cursor-pointer shrink-0',
                  'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                )}
              >
                <X className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              </button>
            </Dialog.Close>
          </div>

          {/* Polite Live Status Region */}
          <div
            role="status"
            aria-live="polite"
            className={cn(
              statusMessage
                ? 'mt-4 flex items-center gap-2 rounded-xl border border-[var(--semantic-positive,#22C55E)]/30 bg-[var(--semantic-positive,#22C55E)]/[0.08] px-3.5 py-2.5 text-xs text-[var(--text-primary,#F4F4F6)]'
                : 'sr-only',
            )}
          >
            {statusMessage && (
              <span
                className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0"
                aria-hidden="true"
              />
            )}
            <span>{statusMessage}</span>
          </div>

          {/* Inline Action Error Alert */}
          {actionError && (
            <div
              role="alert"
              className="mt-4 flex items-start gap-2.5 rounded-xl border border-[var(--semantic-negative,#EF4444)]/35 bg-[var(--semantic-negative,#EF4444)]/[0.08] px-3.5 py-2.5 text-xs text-[var(--text-primary,#F4F4F6)]"
            >
              <AlertCircle
                className="w-4 h-4 text-[var(--semantic-negative,#EF4444)] shrink-0 mt-0.5"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span className="leading-relaxed">{actionError}</span>
            </div>
          )}

          {/* Body: Loading / Fetch Error / Loaded Rows */}
          {isLoading ? (
            <div
              aria-busy="true"
              aria-label="Loading connected accounts"
              className="py-8 flex flex-col items-center justify-center gap-2.5 text-[var(--text-secondary,#A1A1AA)]"
            >
              <Loader2
                className="w-5 h-5 animate-spin text-[var(--accent,#3B82F6)]"
                strokeWidth={1.75}
                aria-hidden="true"
              />
              <p className="text-xs text-[var(--text-secondary,#A1A1AA)]">
                Loading sign-in methods...
              </p>
            </div>
          ) : loadError ? (
            <div
              role="alert"
              className="mt-4 rounded-xl border border-[var(--semantic-negative,#EF4444)]/35 bg-[var(--semantic-negative,#EF4444)]/[0.08] p-4 space-y-3"
            >
              <div className="flex items-start gap-2.5">
                <AlertCircle
                  className="w-4 h-4 text-[var(--semantic-negative,#EF4444)] shrink-0 mt-0.5"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <p className="text-xs leading-relaxed text-[var(--text-primary,#F4F4F6)]">
                  {loadError}
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  void loadIdentities();
                }}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong,rgba(255,255,255,0.16))] bg-[var(--bg-raised,#16161B)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary,#F4F4F6)] cursor-pointer',
                  'hover:bg-[var(--bg-hover,#1F1F26)] transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                )}
              >
                <RotateCcw className="w-3.5 h-3.5" strokeWidth={1.5} aria-hidden="true" />
                <span>Retry</span>
              </button>
            </div>
          ) : identitiesData ? (
            <div className="divide-y divide-[var(--border-hairline,rgba(255,255,255,0.09))]">
              {/* Primary Email & Password Summary Row */}
              <div className="py-4 flex items-center justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="w-9 h-9 rounded-lg bg-[var(--bg-raised,#16161B)] border border-[var(--border-hairline,rgba(255,255,255,0.09))] flex items-center justify-center shrink-0">
                    <Mail
                      className="w-4 h-4 text-[var(--text-secondary,#A1A1AA)]"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                  </div>
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-[var(--text-primary,#F4F4F6)] truncate">
                      {identitiesData.email}
                    </p>
                    <p className="text-xs text-[var(--text-muted,#7E7E88)]">Email &amp; password</p>
                  </div>
                </div>
                <div className="shrink-0 flex items-center gap-1.5 text-xs">
                  {identitiesData.has_password ? (
                    <>
                      <span
                        className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0"
                        aria-hidden="true"
                      />
                      <span className="text-[var(--text-secondary,#A1A1AA)]">
                        Password configured
                      </span>
                    </>
                  ) : (
                    <span className="text-[var(--text-muted,#7E7E88)]">No password set</span>
                  )}
                </div>
              </div>

              {/* OAuth Provider Rows */}
              {OAUTH_PROVIDERS.map((provider) => {
                const identity: ConnectedIdentityDTO | undefined = identitiesData.identities.find(
                  (item) => item.provider === provider.id,
                );
                const isConnected = Boolean(identity);
                const isProviderEnabled =
                  !Array.isArray(identitiesData.enabled_providers) ||
                  identitiesData.enabled_providers.includes(provider.id);
                const isConnectingThis = connectingProvider === provider.id;
                const isConfirmingThis = confirmingProvider === provider.id;
                const isUnlinkingThis = unlinkingProvider === provider.id;

                return (
                  <div key={provider.id} className="py-4 space-y-2.5">
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex items-center gap-3 min-w-0">
                        <div className="w-9 h-9 rounded-lg bg-[var(--bg-raised,#16161B)] border border-[var(--border-hairline,rgba(255,255,255,0.09))] flex items-center justify-center shrink-0">
                          {provider.id === 'google' ? <GoogleMark /> : <GitHubMark />}
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-medium text-[var(--text-primary,#F4F4F6)]">
                              {provider.label}
                            </span>
                            {isConnected ? (
                              <span className="inline-flex items-center gap-1.5 text-xs text-[var(--text-secondary,#A1A1AA)]">
                                <span
                                  className="h-1.5 w-1.5 rounded-full bg-[var(--semantic-positive,#22C55E)] shrink-0"
                                  aria-hidden="true"
                                />
                                <span>Connected</span>
                              </span>
                            ) : (
                              <span className="text-xs text-[var(--text-muted,#7E7E88)]">
                                Not connected
                              </span>
                            )}
                          </div>
                          {isConnected && identity?.provider_email && (
                            <p className="text-xs text-[var(--text-secondary,#A1A1AA)] truncate mt-0.5">
                              {identity.provider_email}
                            </p>
                          )}
                        </div>
                      </div>

                      {/* Row Action Control */}
                      {!isConnected ? (
                        <button
                          type="button"
                          aria-label={`Connect ${provider.label}`}
                          disabled={isAnyActionInFlight || !isProviderEnabled}
                          onClick={() => {
                            void handleConnect(provider.id, provider.label);
                          }}
                          className={cn(
                            'inline-flex items-center justify-center gap-1.5 rounded-lg border border-[var(--accent-border,rgba(59,130,246,0.34))] bg-[var(--accent-soft,rgba(59,130,246,0.14))] px-3 py-1.5 text-xs font-medium text-[var(--text-primary,#F4F4F6)] shrink-0 cursor-pointer',
                            'hover:bg-[var(--accent,#3B82F6)] hover:text-[var(--accent-ink,#FFFFFF)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                            'disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-[var(--accent-soft,rgba(59,130,246,0.14))] disabled:hover:text-[var(--text-primary,#F4F4F6)]',
                          )}
                        >
                          {isConnectingThis && (
                            <Loader2
                              className="w-3.5 h-3.5 animate-spin"
                              strokeWidth={1.5}
                              aria-hidden="true"
                            />
                          )}
                          <span>{isConnectingThis ? 'Connecting...' : 'Connect'}</span>
                        </button>
                      ) : !identity?.can_unlink ? (
                        <button
                          type="button"
                          aria-label={`Disconnect ${provider.label}`}
                          disabled
                          className={cn(
                            'inline-flex items-center justify-center rounded-lg border border-[var(--border-hairline,rgba(255,255,255,0.09))] bg-[var(--bg-raised,#16161B)] px-3 py-1.5 text-xs font-medium text-[var(--text-muted,#7E7E88)] shrink-0',
                            'opacity-50 cursor-not-allowed',
                          )}
                        >
                          Disconnect
                        </button>
                      ) : !isConfirmingThis ? (
                        <button
                          type="button"
                          aria-label={`Disconnect ${provider.label}`}
                          disabled={isAnyActionInFlight}
                          onClick={() => {
                            setActionError(null);
                            setStatusMessage('');
                            setConfirmingProvider(provider.id);
                          }}
                          className={cn(
                            'inline-flex items-center justify-center rounded-lg border border-[var(--border-strong,rgba(255,255,255,0.16))] bg-[var(--bg-raised,#16161B)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary,#A1A1AA)] shrink-0 cursor-pointer',
                            'hover:bg-[var(--bg-hover,#1F1F26)] hover:text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                            'disabled:opacity-50 disabled:cursor-not-allowed',
                          )}
                        >
                          Disconnect
                        </button>
                      ) : null}
                    </div>

                    {!isConnected && !isProviderEnabled && (
                      <p className="text-xs leading-relaxed text-[var(--text-muted,#7E7E88)] pl-12">
                        {provider.label} sign-in is not enabled in this environment.
                      </p>
                    )}

                    {/* Last Active Sign-in Method Guardrail Helper */}
                    {isConnected && !identity?.can_unlink && (
                      <p className="text-xs leading-relaxed text-[var(--text-muted,#7E7E88)] pl-12">
                        Only active sign-in method — connect another account before disconnecting.
                      </p>
                    )}

                    {/* Inline Disconnect Confirmation Bar */}
                    {isConnected && identity?.can_unlink && isConfirmingThis && (
                      <div className="rounded-xl border border-[var(--semantic-negative,#EF4444)]/30 bg-[var(--semantic-negative,#EF4444)]/[0.08] px-3.5 py-2.5 flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
                        <p className="text-xs text-[var(--text-primary,#F4F4F6)]">
                          Disconnect {provider.label} from your account?
                        </p>
                        <div className="flex items-center justify-end gap-2 shrink-0">
                          <button
                            type="button"
                            disabled={isUnlinkingThis}
                            onClick={() => setConfirmingProvider(null)}
                            className={cn(
                              'rounded-lg border border-[var(--border-strong,rgba(255,255,255,0.16))] bg-[var(--bg-raised,#16161B)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary,#F4F4F6)] cursor-pointer',
                              'hover:bg-[var(--bg-hover,#1F1F26)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                              'disabled:opacity-50 disabled:cursor-not-allowed',
                            )}
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            aria-label={`Confirm disconnect ${provider.label}`}
                            disabled={isUnlinkingThis}
                            onClick={() => {
                              void handleConfirmUnlink(provider.id, provider.label);
                            }}
                            className={cn(
                              'inline-flex items-center gap-1.5 rounded-lg border border-[var(--semantic-negative,#EF4444)]/40 bg-[var(--semantic-negative,#EF4444)]/20 px-2.5 py-1.5 text-xs font-medium text-[#FCA5A5] cursor-pointer',
                              'hover:bg-[var(--semantic-negative,#EF4444)]/30 hover:text-[var(--text-primary,#F4F4F6)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#60A5FA)]',
                              'disabled:opacity-50 disabled:cursor-not-allowed',
                            )}
                          >
                            {isUnlinkingThis && (
                              <Loader2
                                className="w-3.5 h-3.5 animate-spin"
                                strokeWidth={1.5}
                                aria-hidden="true"
                              />
                            )}
                            <span>
                              {isUnlinkingThis ? 'Disconnecting...' : 'Confirm disconnect'}
                            </span>
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : null}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export default ConnectedAccountsModal;
