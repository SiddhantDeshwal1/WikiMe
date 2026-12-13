'use client';

import React, { useEffect, useId, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  ArrowUpRight,
  Bell,
  CheckCircle2,
  Loader2,
  LogOut,
  ShieldCheck,
  Sparkles,
  User,
} from 'lucide-react';
import { toast } from 'sonner';
import { ConnectedAccountsSection } from '@/components/auth/ConnectedAccountsModal';
import { AlertStack, type AlertStackItem, type AlertVariant } from '@/components/ui/alert-stack';
import {
  ApiError,
  clearWorkspaceAndSessionCaches,
  logoutSession,
  updateUserPreferences,
} from '@/lib/apiClient';
import { INGEST_LIMITS } from '@/lib/constants';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

const focusRingClass =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

const quickLinkClass = cn(
  'inline-flex items-center justify-between gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-3.5 py-2.5 text-sm text-[var(--text-primary)]',
  'hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)] transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
  focusRingClass,
);

const TEST_ALERT_TEMPLATES: readonly Omit<AlertStackItem, 'id'>[] = [
  {
    variant: 'success',
    title: 'Knowledge source indexed',
    body: 'All extracted claims are searchable across your workspace.',
  },
  {
    variant: 'info',
    title: 'Sync status check',
    body: 'Workspace memory snapshots and preferences are up to date.',
  },
  {
    variant: 'warning',
    title: 'Claim review recommended',
    body: 'One incoming note overlaps with an existing summary.',
  },
  {
    variant: 'error',
    title: 'Source fetch interrupted',
    body: 'Retry ingestion or paste the excerpt in Dead Reports Triage.',
  },
];

const INITIAL_PREVIEW_ALERTS: AlertStackItem[] = [
  {
    id: 'preview-success',
    variant: 'success',
    title: 'Preferences synced',
    body: 'Your workspace settings are persisted to your account.',
  },
  {
    id: 'preview-info',
    variant: 'info',
    title: 'Status alerts ready',
    body: 'Trigger a test alert above or dismiss items to preview the empty state.',
  },
];

function formatMiB(bytes: number): string {
  return `${Math.round(bytes / (1024 * 1024))} MiB`;
}

function formatAcknowledgedTimestamp(value: string | null): string {
  if (!value) {
    return 'Not yet acknowledged';
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return `Acknowledged ${parsed.toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  })}`;
}

interface SettingsSwitchRowProps {
  label: string;
  description: string;
  checked: boolean;
  disabled?: boolean;
  onToggle: () => void;
}

/** Accessible Archival Graphite toggle row with switch role and reduced-motion transition. */
function SettingsSwitchRow({
  label,
  description,
  checked,
  disabled = false,
  onToggle,
}: SettingsSwitchRowProps) {
  const labelId = useId();
  const descriptionId = useId();

  return (
    <div className="flex items-start justify-between gap-4 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 space-y-1">
        <p id={labelId} className="text-sm font-medium text-[var(--text-primary)]">
          {label}
        </p>
        <p id={descriptionId} className="text-xs leading-relaxed text-[var(--text-secondary)]">
          {description}
        </p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-labelledby={labelId}
        aria-describedby={descriptionId}
        disabled={disabled}
        onClick={onToggle}
        className={cn(
          'relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border p-0.5 cursor-pointer',
          'transition-[background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          focusRingClass,
          checked
            ? 'border-[var(--accent-border)] bg-[var(--accent)]'
            : 'border-[var(--border-strong)] bg-[var(--bg-raised)]',
          disabled && 'opacity-50 cursor-not-allowed',
        )}
      >
        <span
          aria-hidden="true"
          className={cn(
            'block h-4 w-4 rounded-full bg-[var(--btn-primary-bg)] shadow-sm',
            'transition-transform duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            checked ? 'translate-x-5' : 'translate-x-0',
          )}
        />
      </button>
    </div>
  );
}

/**
 * Dedicated `/settings` dashboard consolidating account info, connected accounts,
 * privacy preferences, workspace settings, alert stack preview, and session actions.
 */
export function SettingsView() {
  const router = useRouter();

  const userId = useAuthStore((s) => s.userId);
  const email = useAuthStore((s) => s.email);
  const displayName = useAuthStore((s) => s.displayName);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';
  const orgId = useAuthStore((s) => s.orgId);
  const role = useAuthStore((s) => s.role);
  const shareTestingData = useAuthStore((s) => s.shareTestingData);
  const privacyNoticeAcknowledgedAt = useAuthStore((s) => s.privacyNoticeAcknowledgedAt);
  const setUserProfileState = useAuthStore((s) => s.setUserProfileState);
  const clearAuth = useAuthStore((s) => s.clearAuth);

  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const setIncognitoMode = useUIStore((s) => s.setIncognitoMode);
  const isThinkModeActive = useUIStore((s) => s.isThinkModeActive);
  const setThinkMode = useUIStore((s) => s.setThinkMode);

  const [nameInput, setNameInput] = useState(displayName ?? '');
  const [isSavingName, setIsSavingName] = useState(false);
  const [nameError, setNameError] = useState<string | null>(null);
  const [isUpdatingPrivacy, setIsUpdatingPrivacy] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);

  const [previewAlerts, setPreviewAlerts] = useState<AlertStackItem[]>(INITIAL_PREVIEW_ALERTS);
  const testAlertIndexRef = useRef(0);
  const testAlertSeqRef = useRef(1);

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

  const handleToggleTestingData = async () => {
    if (isUpdatingPrivacy) return;
    const next = !shareTestingData;
    setIsUpdatingPrivacy(true);
    try {
      const response = await updateUserPreferences({
        share_testing_data: next,
        acknowledge_privacy_notice: true,
      });
      setUserProfileState({
        shareTestingData:
          response?.user?.share_testing_data !== undefined
            ? Boolean(response.user.share_testing_data)
            : next,
        privacyNoticeAcknowledged:
          response?.user?.privacy_notice_acknowledged !== undefined
            ? Boolean(response.user.privacy_notice_acknowledged)
            : true,
        privacyNoticeAcknowledgedAt:
          response?.user?.privacy_notice_acknowledged_at !== undefined
            ? response.user.privacy_notice_acknowledged_at
            : privacyNoticeAcknowledgedAt,
      });
      toast.success(next ? 'Testing data sharing enabled' : 'Testing data sharing disabled');
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : 'Unable to update privacy preferences. Please try again.';
      toast.error(message);
    } finally {
      setIsUpdatingPrivacy(false);
    }
  };

  const handleSendTestAlert = (variant?: AlertVariant) => {
    const template = variant
      ? (TEST_ALERT_TEMPLATES.find((item) => item.variant === variant) ?? TEST_ALERT_TEMPLATES[0])
      : TEST_ALERT_TEMPLATES[testAlertIndexRef.current % TEST_ALERT_TEMPLATES.length];

    if (!variant) {
      testAlertIndexRef.current += 1;
    }

    const nextId = `test-alert-${testAlertSeqRef.current++}`;
    setPreviewAlerts((prev) => [{ id: nextId, ...template }, ...prev].slice(0, 4));
  };

  const handleDismissAlert = (id: AlertStackItem['id']) => {
    setPreviewAlerts((prev) => prev.filter((item) => item.id !== id));
  };

  const handleLogout = async () => {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await logoutSession();
    } catch {
      // Clear local session even if network logout fails
    } finally {
      clearAuth();
      clearWorkspaceAndSessionCaches();
      setIsLoggingOut(false);
      router.replace('/login');
    }
  };

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)]">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Settings
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Manage your account profile, connected sign-in methods, privacy controls, and workspace
            defaults.
          </p>
        </header>

        {/* a) Account & Profile Info */}
        <section aria-labelledby="settings-account-heading" className={cardClass}>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-4 border-b border-[var(--border-hairline)]">
            <div className="flex items-center gap-2.5">
              <User
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <h2
                id="settings-account-heading"
                className="text-base font-medium text-[var(--text-primary)]"
              >
                Account &amp; Profile
              </h2>
            </div>
            <Link
              href="/profile"
              className={cn(
                'inline-flex items-center gap-1.5 text-xs font-medium text-[var(--accent-ring)] hover:text-[var(--text-primary)] transition-colors duration-150 motion-reduce:transition-none rounded-md px-1.5 py-1 -mx-1.5',
                focusRingClass,
              )}
            >
              <span>View AI token usage</span>
              <ArrowUpRight className="w-3.5 h-3.5" strokeWidth={1.5} aria-hidden="true" />
            </Link>
          </div>

          <form onSubmit={(e) => void handleSaveName(e)} className="pt-5 space-y-3">
            <label
              htmlFor="settings-display-name"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Display name
            </label>
            <div className="flex flex-col sm:flex-row gap-3">
              <input
                id="settings-display-name"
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
                    strokeWidth={1.5}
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

          <dl className="mt-6 grid grid-cols-1 sm:grid-cols-2 gap-4 pt-5 border-t border-[var(--border-hairline)]">
            <div className="space-y-1">
              <dt className="text-xs text-[var(--text-muted)]">Email</dt>
              <dd className="flex flex-wrap items-center gap-2 text-sm text-[var(--text-primary)]">
                <span className="truncate">{email || 'Unavailable'}</span>
                {email && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-[var(--semantic-positive-border)] bg-[var(--semantic-positive-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--semantic-positive)]">
                    <CheckCircle2 className="w-3 h-3" strokeWidth={1.75} aria-hidden="true" />
                    <span>Verified</span>
                  </span>
                )}
              </dd>
            </div>

            <div className="space-y-1">
              <dt className="text-xs text-[var(--text-muted)]">User ID</dt>
              <dd className="font-mono text-xs text-[var(--text-secondary)] break-all">
                {userId || '—'}
              </dd>
            </div>

            <div className="space-y-1">
              <dt className="text-xs text-[var(--text-muted)]">Active workspace</dt>
              <dd className="text-sm text-[var(--text-primary)]">{workspaceName}</dd>
            </div>

            <div className="space-y-1">
              <dt className="text-xs text-[var(--text-muted)]">Role</dt>
              <dd className="text-sm text-[var(--text-primary)] capitalize">{role || 'member'}</dd>
            </div>

            <div className="space-y-1 sm:col-span-2">
              <dt className="text-xs text-[var(--text-muted)]">Organization ID</dt>
              <dd className="font-mono text-xs text-[var(--text-secondary)] break-all">
                {orgId || '—'}
              </dd>
            </div>
          </dl>
        </section>

        {/* b) Connected Sign-In Methods */}
        <section aria-labelledby="settings-connected-heading" className={cardClass}>
          <div className="pb-2 border-b border-[var(--border-hairline)] space-y-1">
            <h2
              id="settings-connected-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Connected sign-in methods
            </h2>
            <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
              Manage the email and OAuth providers linked to your WikiMe account.
            </p>
          </div>
          <ConnectedAccountsSection />
        </section>

        {/* c) Privacy & Testing Data Preferences */}
        <section aria-labelledby="settings-privacy-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <ShieldCheck
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={1.5}
              aria-hidden="true"
            />
            <h2
              id="settings-privacy-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Privacy &amp; Testing Data
            </h2>
          </div>

          <div className="pt-4 divide-y divide-[var(--border-hairline)]">
            <div className="pb-3 space-y-2">
              <SettingsSwitchRow
                label="Share data for testing purposes"
                description="Allow anonymized workspace prompts and quality signals to help evaluate WikiMe retrieval accuracy."
                checked={shareTestingData}
                disabled={isUpdatingPrivacy}
                onToggle={() => {
                  void handleToggleTestingData();
                }}
              />
              <p className="text-xs text-[var(--text-muted)]">
                Privacy notice status: {formatAcknowledgedTimestamp(privacyNoticeAcknowledgedAt)}
              </p>
            </div>

            <SettingsSwitchRow
              label="Temporary chat mode"
              description="Keep new chat turns out of persisted conversation history for this session."
              checked={isIncognitoMode}
              onToggle={() => setIncognitoMode(!isIncognitoMode)}
            />
          </div>
        </section>

        {/* d) Chat & Knowledge Workspace Settings */}
        <section aria-labelledby="settings-workspace-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <Sparkles
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={1.5}
              aria-hidden="true"
            />
            <h2
              id="settings-workspace-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Chat &amp; Knowledge Workspace
            </h2>
          </div>

          <div className="pt-4 space-y-5">
            <SettingsSwitchRow
              label="Think mode"
              description="Enable deeper multi-step reasoning stages by default when starting chat queries."
              checked={isThinkModeActive}
              onToggle={() => setThinkMode(!isThinkModeActive)}
            />

            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] p-4 space-y-2.5">
              <p className="text-xs font-medium text-[var(--text-primary)]">
                Knowledge upload bounds
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-[var(--text-secondary)]">
                <p>Max {INGEST_LIMITS.MAX_FILES} files per batch</p>
                <p>{formatMiB(INGEST_LIMITS.MAX_FILE_BYTES)} per file</p>
                <p>{formatMiB(INGEST_LIMITS.MAX_TOTAL_BYTES)} total</p>
                <p className="font-mono text-[11px] text-[var(--text-muted)]">
                  {INGEST_LIMITS.ACCEPTED_EXTENSIONS.join(', ')}
                </p>
              </div>
            </div>

            <div className="space-y-2">
              <p className="text-xs font-medium text-[var(--text-secondary)]">Quick navigation</p>
              <nav
                aria-label="Workspace quick links"
                className="grid grid-cols-1 sm:grid-cols-2 gap-2.5"
              >
                <Link href="/profile" className={quickLinkClass}>
                  <span>AI token usage &amp; profile</span>
                  <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)]" aria-hidden="true" />
                </Link>
                <Link href="/chat" className={quickLinkClass}>
                  <span>Knowledge chat</span>
                  <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)]" aria-hidden="true" />
                </Link>
                <Link href="/triage" className={quickLinkClass}>
                  <span>Dead reports triage</span>
                  <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)]" aria-hidden="true" />
                </Link>
                <Link href="/conflicts" className={quickLinkClass}>
                  <span>Conflict resolution</span>
                  <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)]" aria-hidden="true" />
                </Link>
              </nav>
            </div>
          </div>
        </section>

        {/* e) Notifications & Alerts Design Showcase / Preview + Session */}
        <section aria-labelledby="settings-alerts-heading" className={cardClass}>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-4 border-b border-[var(--border-hairline)]">
            <div className="flex items-center gap-2.5">
              <Bell
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <div>
                <h2
                  id="settings-alerts-heading"
                  className="text-base font-medium text-[var(--text-primary)]"
                >
                  Notifications &amp; Alert Preview
                </h2>
                <p className="text-xs text-[var(--text-secondary)]">
                  Preview semantic AlertStack notifications and manage your active session.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => handleSendTestAlert()}
              className={cn(
                'inline-flex items-center justify-center h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--bg-raised)] px-3.5 text-xs font-medium text-[var(--text-primary)] cursor-pointer shrink-0',
                'hover:bg-[var(--bg-hover)] transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                focusRingClass,
              )}
            >
              Send test alert
            </button>
          </div>

          <div className="pt-5 space-y-5">
            <AlertStack
              items={previewAlerts}
              onDismiss={handleDismissAlert}
              className="max-w-none"
            />

            <div className="pt-4 border-t border-[var(--border-hairline)] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div className="space-y-0.5">
                <p className="text-sm font-medium text-[var(--text-primary)]">Session</p>
                <p className="text-xs text-[var(--text-secondary)]">
                  Sign out of this device and clear local workspace caches.
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  void handleLogout();
                }}
                disabled={isLoggingOut}
                className={cn(
                  'inline-flex items-center justify-center gap-2 h-9 rounded-xl border border-[var(--semantic-negative-border)] bg-[var(--semantic-negative-soft)] px-4 text-xs font-medium text-[var(--semantic-negative-text)] cursor-pointer shrink-0',
                  'hover:bg-[var(--semantic-negative)]/20 hover:text-[var(--text-primary)] transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  focusRingClass,
                  'disabled:opacity-50 disabled:cursor-not-allowed',
                )}
              >
                <LogOut className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
                <span>{isLoggingOut ? 'Logging out' : 'Log out'}</span>
              </button>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

export default SettingsView;
