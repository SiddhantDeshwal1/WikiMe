'use client';

import React, { useEffect, useState } from 'react';
import { CheckCircle2, KeyRound, Loader2, User } from 'lucide-react';
import { toast } from 'sonner';
import { ConnectedAccountsSection } from '@/components/auth/ConnectedAccountsModal';
import { ApiError, updateUserPreferences } from '@/lib/apiClient';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

const focusRingClass =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

/**
 * `/settings/account` view for editing Account Identity and managing Connected accounts.
 */
export function AccountSettingsView() {
  const email = useAuthStore((s) => s.email);
  const displayName = useAuthStore((s) => s.displayName);
  const setUserProfileState = useAuthStore((s) => s.setUserProfileState);

  const [nameInput, setNameInput] = useState(displayName ?? '');
  const [isSavingName, setIsSavingName] = useState(false);
  const [nameError, setNameError] = useState<string | null>(null);

  useEffect(() => {
    setNameInput(displayName ?? '');
  }, [displayName]);

  const trimmedName = nameInput.trim();
  const currentStoredName = (displayName ?? '').trim();
  const isNameDirty = trimmedName.length > 0 && trimmedName !== currentStoredName;

  const handleSaveName = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!trimmedName || isSavingName) return;

    setNameError(null);
    setIsSavingName(true);
    try {
      const response = await updateUserPreferences({ display_name: trimmedName });
      setUserProfileState({
        displayName: response?.user?.display_name ?? trimmedName,
      });
      toast.success('Profile updated');
    } catch (err) {
      const message =
        err instanceof ApiError ? err.message : 'Unable to update display name. Please try again.';
      setNameError(message);
      toast.error(message);
    } finally {
      setIsSavingName(false);
    }
  };

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] font-sans">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Accounts
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Manage your account identity and linked sign-in providers.
          </p>
        </header>

        {/* Account Identity */}
        <section aria-labelledby="account-identity-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <User
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="account-identity-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Account identity
            </h2>
          </div>

          <form onSubmit={(e) => void handleSaveName(e)} className="pt-5 space-y-3">
            <label
              htmlFor="account-display-name"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Display name
            </label>
            <div className="flex flex-col sm:flex-row gap-3">
              <input
                id="account-display-name"
                type="text"
                value={nameInput}
                onChange={(e) => setNameInput(e.target.value)}
                placeholder="Your name"
                maxLength={120}
                className={cn(
                  'flex-1 h-10 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-3.5 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)]',
                  'focus:outline-none focus:border-[var(--border-strong)] focus:ring-2 focus:ring-[var(--accent-ring)]',
                )}
              />
              <button
                type="submit"
                disabled={!isNameDirty || isSavingName}
                className={cn(
                  'inline-flex items-center justify-center gap-2 h-10 rounded-xl bg-[var(--btn-primary-bg)] px-4 text-sm font-medium text-[var(--btn-primary-ink)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] cursor-pointer shrink-0',
                  'hover:bg-[var(--btn-primary-hover)] transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  focusRingClass,
                  'disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-[var(--btn-primary-bg)]',
                )}
              >
                {isSavingName && (
                  <Loader2
                    className="w-4 h-4 animate-spin motion-reduce:animate-none"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                )}
                <span>{isSavingName ? 'Saving' : 'Save name'}</span>
              </button>
            </div>
            {nameError && (
              <p role="alert" className="text-xs text-[var(--semantic-negative-text)]">
                {nameError}
              </p>
            )}
          </form>

          <dl className="mt-6 pt-5 border-t border-[var(--border-hairline)]">
            <div className="space-y-1">
              <dt className="text-xs text-[var(--text-muted)]">Email</dt>
              <dd className="flex flex-wrap items-center gap-2 text-sm text-[var(--text-primary)]">
                <span className="truncate">{email || 'Unavailable'}</span>
                {email && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-[var(--semantic-positive-border)] bg-[var(--semantic-positive-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--semantic-positive)]">
                    <CheckCircle2 className="w-3 h-3" strokeWidth={2} aria-hidden="true" />
                    <span>Verified</span>
                  </span>
                )}
              </dd>
            </div>
          </dl>
        </section>

        {/* Connected Accounts */}
        <section aria-labelledby="account-connected-heading" className={cardClass}>
          <div className="pb-3 border-b border-[var(--border-hairline)] space-y-1">
            <div className="flex items-center gap-2.5">
              <KeyRound
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <h2
                id="account-connected-heading"
                className="text-base font-medium text-[var(--text-primary)]"
              >
                Connected accounts
              </h2>
            </div>
            <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
              Manage the email and OAuth providers linked to your WikiMe account.
            </p>
          </div>
          <ConnectedAccountsSection />
        </section>
      </div>
    </div>
  );
}

export default AccountSettingsView;
