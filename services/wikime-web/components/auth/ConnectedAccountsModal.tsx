'use client';

import React, { useCallback, useContext, useEffect, useMemo, useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { QueryClientContext } from '@tanstack/react-query';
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
import { useAuthStore } from '@/stores/authStore';
import { cn } from '@/lib/utils';

const IDENTITIES_CACHE_FRESH_MS = 5 * 60 * 1000;

export interface ConnectedAccountsSectionProps {
  active?: boolean;
  onNavigate?: (url: string) => void;
  className?: string;
}

export interface ConnectedAccountsModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onNavigate?: (url: string) => void;
}

const OAUTH_PROVIDERS: readonly { id: OAuthProviderType; label: string }[] = [
  { id: 'google', label: 'Google' },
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

/**
 * Reusable sign-in methods list (Email/Password summary + OAuth Connect / Confirmed Disconnect).
 */
export function ConnectedAccountsSection({
  active = true,
  onNavigate = defaultNavigate,
  className,
}: ConnectedAccountsSectionProps) {
  const queryClient = useContext(QueryClientContext) ?? null;
  const userId = useAuthStore((s) => s.userId);
  const identitiesQueryKey = useMemo(
    () => (userId ? (['auth-identities', userId] as const) : null),
    [userId],
  );

  const [identitiesData, setIdentitiesData] = useState<AuthIdentitiesResponseDTO | null>(() => {
    if (!queryClient || !identitiesQueryKey) return null;
    return queryClient.getQueryData<AuthIdentitiesResponseDTO>(identitiesQueryKey) ?? null;
  });
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState('');
  const [connectingProvider, setConnectingProvider] = useState<OAuthProviderType | null>(null);
  const [confirmingProvider, setConfirmingProvider] = useState<OAuthProviderType | null>(null);
  const [unlinkingProvider, setUnlinkingProvider] = useState<OAuthProviderType | null>(null);

  const writeIdentitiesCache = useCallback(
    (data: AuthIdentitiesResponseDTO) => {
      if (queryClient && identitiesQueryKey) {
        queryClient.setQueryData(identitiesQueryKey, data);
      }
    },
    [identitiesQueryKey, queryClient],
  );

  const loadIdentities = useCallback(
    async (isCancelled?: () => boolean, silent = false) => {
      if (!silent) {
        setIsLoading(true);
      }
      setLoadError(null);
      try {
        const response = await fetchConnectedIdentities();
        if (isCancelled?.()) return;
        setIdentitiesData(response);
        writeIdentitiesCache(response);
      } catch (err) {
        if (isCancelled?.()) return;
        if (!silent) {
          const message =
            err instanceof ApiError
              ? err.message
              : 'Unable to load connected accounts. Please try again.';
          setLoadError(message);
        }
      } finally {
        if (!isCancelled?.() && !silent) {
          setIsLoading(false);
        }
      }
    },
    [writeIdentitiesCache],
  );

  useEffect(() => {
    if (!active) return;

    let cancelled = false;
    setActionError(null);
    setStatusMessage('');
    setConfirmingProvider(null);
    setConnectingProvider(null);
    setUnlinkingProvider(null);

    if (queryClient && identitiesQueryKey) {
      const cached = queryClient.getQueryData<AuthIdentitiesResponseDTO>(identitiesQueryKey);
      const queryState = queryClient.getQueryState(identitiesQueryKey);
      const updatedAt = queryState?.dataUpdatedAt ?? 0;
      const isFresh = Boolean(
        cached && updatedAt > 0 && Date.now() - updatedAt < IDENTITIES_CACHE_FRESH_MS,
      );

      if (cached) {
        setIdentitiesData(cached);
        setLoadError(null);
        setIsLoading(false);
        if (!isFresh) {
          void loadIdentities(() => cancelled, true);
        }
        return () => {
          cancelled = true;
        };
      }
    }

    void loadIdentities(() => cancelled, false);

    return () => {
      cancelled = true;
    };
  }, [active, identitiesQueryKey, loadIdentities, queryClient]);

  const handleConnect = async (provider: OAuthProviderType, label: string) => {
    setActionError(null);
    setStatusMessage('');
    setConfirmingProvider(null);
    setConnectingProvider(provider);

    try {
      const res = await startOAuthProviderLink(provider);
      if (queryClient && identitiesQueryKey) {
        void queryClient.invalidateQueries({ queryKey: identitiesQueryKey });
      }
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
      const prevData =
        identitiesData ??
        (queryClient && identitiesQueryKey
          ? queryClient.getQueryData<AuthIdentitiesResponseDTO>(identitiesQueryKey)
          : undefined) ??
        null;
      const nextData = isAuthIdentitiesResponse(result)
        ? result
        : prevData
          ? applyOptimisticUnlink(prevData, provider)
          : null;
      if (nextData) {
        setIdentitiesData(nextData);
        writeIdentitiesCache(nextData);
      }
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
    <div className={className}>
      {/* Polite Live Status Region */}
      <div
        role="status"
        aria-live="polite"
        className={cn(
          statusMessage
            ? 'mt-4 flex items-center gap-2 rounded-lg border border-[var(--semantic-positive-border,rgba(76,195,138,0.28))] bg-[var(--semantic-positive-soft,rgba(76,195,138,0.12))] px-3 py-2 text-xs text-[var(--text-primary,#EDEDED)]'
            : 'sr-only',
        )}
      >
        {statusMessage && (
          <span
            className="h-2 w-2 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0"
            aria-hidden="true"
          />
        )}
        <span>{statusMessage}</span>
      </div>

      {/* Inline Action Error Alert */}
      {actionError && (
        <div
          role="alert"
          className="mt-4 flex items-start gap-2 rounded-lg border border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] px-3 py-2 text-xs text-[var(--text-primary,#EDEDED)]"
        >
          <span className="h-5 flex items-center shrink-0">
            <AlertCircle
              className="w-4 h-4 text-[var(--semantic-negative,#E5484D)]"
              strokeWidth={2}
              aria-hidden="true"
            />
          </span>
          <span className="leading-5">{actionError}</span>
        </div>
      )}

      {/* Body: Loading / Fetch Error / Loaded Rows */}
      {isLoading ? (
        <div
          aria-busy="true"
          aria-label="Loading connected accounts"
          className="py-8 flex flex-col items-center justify-center gap-3 text-[var(--text-secondary,#A1A1A6)]"
        >
          <Loader2
            className="w-4 h-4 animate-spin motion-reduce:animate-none text-[var(--text-secondary,#A1A1A6)]"
            strokeWidth={2}
            aria-hidden="true"
          />
          <p className="text-xs text-[var(--text-secondary,#A1A1A6)]">Loading sign-in methods</p>
        </div>
      ) : loadError ? (
        <div
          role="alert"
          className="mt-4 rounded-lg border border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] p-4 space-y-3"
        >
          <div className="flex items-start gap-2">
            <span className="h-5 flex items-center shrink-0">
              <AlertCircle
                className="w-4 h-4 text-[var(--semantic-negative,#E5484D)]"
                strokeWidth={2}
                aria-hidden="true"
              />
            </span>
            <p className="text-xs leading-5 text-[var(--text-primary,#EDEDED)]">{loadError}</p>
          </div>
          <button
            type="button"
            onClick={() => {
              void loadIdentities();
            }}
            className={cn(
              'inline-flex items-center gap-2 h-8 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-3 text-xs font-medium text-[var(--text-primary,#EDEDED)] cursor-pointer',
              'hover:bg-[var(--bg-hover,#2B2B2E)] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
            )}
          >
            <RotateCcw
              className="w-4 h-4 text-[var(--text-secondary,#A1A1A6)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <span>Retry</span>
          </button>
        </div>
      ) : identitiesData ? (
        <div className="divide-y divide-[var(--border-hairline,rgba(237,237,237,0.08))]">
          {/* Primary Email & Password Summary Row */}
          <div className="py-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-8 h-8 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] flex items-center justify-center shrink-0">
                <Mail
                  className="w-4 h-4 text-[var(--text-secondary,#A1A1A6)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
              </div>
              <div className="min-w-0">
                <p className="text-sm font-medium text-[var(--text-primary,#EDEDED)] truncate">
                  {identitiesData.email}
                </p>
                <p className="text-xs text-[var(--text-muted,#85858B)]">Email &amp; password</p>
              </div>
            </div>
            <div className="shrink-0 flex items-center gap-2 text-xs">
              {identitiesData.has_password ? (
                <>
                  <span
                    className="h-2 w-2 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0"
                    aria-hidden="true"
                  />
                  <span className="text-[var(--text-secondary,#A1A1A6)]">Password configured</span>
                </>
              ) : (
                <span className="text-[var(--text-muted,#85858B)]">No password set</span>
              )}
            </div>
          </div>

          {/* OAuth Provider Rows */}
          {OAUTH_PROVIDERS.filter((provider) =>
            identitiesData.enabled_providers.includes(provider.id),
          ).map((provider) => {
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
              <div key={provider.id} className="py-4 space-y-3">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-8 h-8 rounded-lg bg-[var(--bg-raised,#232325)] border border-[var(--border-hairline,rgba(237,237,237,0.08))] flex items-center justify-center shrink-0">
                      <GoogleMark />
                    </div>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-[var(--text-primary,#EDEDED)]">
                          {provider.label}
                        </span>
                        {isConnected ? (
                          <span className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary,#A1A1A6)]">
                            <span
                              className="h-2 w-2 rounded-full bg-[var(--semantic-positive,#4CC38A)] shrink-0"
                              aria-hidden="true"
                            />
                            <span>Connected</span>
                          </span>
                        ) : (
                          <span className="text-xs text-[var(--text-muted,#85858B)]">
                            Not connected
                          </span>
                        )}
                      </div>
                      {isConnected && identity?.provider_email && (
                        <p className="text-xs text-[var(--text-secondary,#A1A1A6)] truncate mt-1">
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
                        'inline-flex items-center justify-center gap-2 h-8 rounded-lg bg-[var(--btn-primary-bg,#EDEDED)] px-3 text-xs font-medium text-[var(--btn-primary-ink,#141415)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] shrink-0 cursor-pointer',
                        'hover:bg-[var(--btn-primary-hover,#FFFFFF)] transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
                        'disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-[var(--btn-primary-bg,#EDEDED)]',
                      )}
                    >
                      {isConnectingThis && (
                        <Loader2
                          className="w-4 h-4 animate-spin motion-reduce:animate-none"
                          strokeWidth={2}
                          aria-hidden="true"
                        />
                      )}
                      <span>{isConnectingThis ? 'Connecting' : 'Connect'}</span>
                    </button>
                  ) : !identity?.can_unlink ? (
                    <button
                      type="button"
                      aria-label={`Disconnect ${provider.label}`}
                      disabled
                      className={cn(
                        'inline-flex items-center justify-center h-8 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-3 text-xs font-medium text-[var(--text-muted,#85858B)] shrink-0',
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
                        'inline-flex items-center justify-center h-8 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-3 text-xs font-medium text-[var(--text-secondary,#A1A1A6)] shrink-0 cursor-pointer',
                        'hover:bg-[var(--bg-hover,#2B2B2E)] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] hover:text-[var(--text-primary,#EDEDED)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
                        'disabled:opacity-50 disabled:cursor-not-allowed',
                      )}
                    >
                      Disconnect
                    </button>
                  ) : null}
                </div>

                {!isConnected && !isProviderEnabled && (
                  <p className="text-xs leading-relaxed text-[var(--text-muted,#85858B)] pl-11">
                    {provider.label} sign-in is not enabled in this environment
                  </p>
                )}

                {/* Last Active Sign-in Method Guardrail Helper */}
                {isConnected && !identity?.can_unlink && (
                  <p className="text-xs leading-relaxed text-[var(--text-muted,#85858B)] pl-11">
                    Only active sign-in method — connect another account before disconnecting.
                  </p>
                )}

                {/* Inline Disconnect Confirmation Bar */}
                {isConnected && identity?.can_unlink && isConfirmingThis && (
                  <div className="rounded-lg border border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] px-3 py-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <p className="text-xs text-[var(--text-primary,#EDEDED)]">
                      Disconnect {provider.label} from your account?
                    </p>
                    <div className="flex items-center justify-end gap-2 shrink-0">
                      <button
                        type="button"
                        disabled={isUnlinkingThis}
                        onClick={() => setConfirmingProvider(null)}
                        className={cn(
                          'h-8 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-3 text-xs font-medium text-[var(--text-primary,#EDEDED)] cursor-pointer',
                          'hover:bg-[var(--bg-hover,#2B2B2E)] hover:border-[var(--border-strong,rgba(237,237,237,0.14))] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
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
                          'inline-flex items-center gap-2 h-8 rounded-lg border border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] px-3 text-xs font-medium text-[var(--semantic-negative-text,#F2A2A5)] cursor-pointer',
                          'hover:bg-[var(--semantic-negative,#E5484D)]/20 hover:text-[var(--text-primary,#EDEDED)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
                          'disabled:opacity-50 disabled:cursor-not-allowed',
                        )}
                      >
                        {isUnlinkingThis && (
                          <Loader2
                            className="w-4 h-4 animate-spin motion-reduce:animate-none"
                            strokeWidth={2}
                            aria-hidden="true"
                          />
                        )}
                        <span>{isUnlinkingThis ? 'Disconnecting' : 'Confirm disconnect'}</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

/**
 * Radix Dialog wrapper around ConnectedAccountsSection for quick access from the UserAvatar menu.
 */
export function ConnectedAccountsModal({
  open,
  onOpenChange,
  onNavigate = defaultNavigate,
}: ConnectedAccountsModalProps) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="wm-backdrop fixed inset-0 z-50 bg-[var(--bg-rail,#0F0F10)]/80 backdrop-blur-[2px] transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none" />
        <Dialog.Content
          className={cn(
            'wm-dialog fixed left-1/2 top-1/2 z-50 w-[calc(100vw-2rem)] max-w-[480px] -translate-x-1/2 -translate-y-1/2',
            'rounded-2xl border border-[var(--border-strong,rgba(237,237,237,0.14))] bg-[var(--bg-card,#19191B)] p-5 sm:p-6 text-[var(--text-primary,#EDEDED)]',
            'selection:bg-[var(--accent-soft,rgba(75,131,242,0.12))] selection:text-[var(--text-primary,#EDEDED)]',
            'focus:outline-none',
          )}
        >
          {/* Header */}
          <div className="flex items-start justify-between gap-4 pb-4 border-b border-[var(--border-hairline,rgba(237,237,237,0.08))]">
            <div className="min-w-0 space-y-1">
              <Dialog.Title className="text-base font-medium text-[var(--text-primary,#EDEDED)]">
                Connected accounts
              </Dialog.Title>
              <Dialog.Description className="text-xs leading-relaxed text-[var(--text-secondary,#A1A1A6)]">
                Manage the sign-in methods linked to your WikiMe account
              </Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <button
                type="button"
                aria-label="Close connected accounts"
                className={cn(
                  'rounded-lg p-2 -mr-1 -mt-1 text-[var(--text-muted,#85858B)] hover:bg-[var(--bg-hover,#2B2B2E)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer shrink-0',
                  'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7CA6F8)]',
                )}
              >
                <X className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
              </button>
            </Dialog.Close>
          </div>

          <ConnectedAccountsSection active={open} onNavigate={onNavigate} />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export default ConnectedAccountsModal;
