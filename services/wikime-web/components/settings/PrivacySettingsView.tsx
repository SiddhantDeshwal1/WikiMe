'use client';

import React, { useId, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { toast } from 'sonner';
import { ApiError, updateUserPreferences } from '@/lib/apiClient';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

const focusRingClass =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

export function formatAcknowledgedTimestamp(value: string | null): string {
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

export interface SettingsSwitchRowProps {
  label: string;
  description: string;
  checked: boolean;
  disabled?: boolean;
  onToggle: () => void;
}

/** Accessible Archival Graphite toggle row with switch role and reduced-motion transition. */
export function SettingsSwitchRow({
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

/** Reusable privacy testing data toggle + notice timestamp backed by `updateUserPreferences`. */
export function TestingDataPrivacyControl() {
  const shareTestingData = useAuthStore((s) => s.shareTestingData);
  const privacyNoticeAcknowledgedAt = useAuthStore((s) => s.privacyNoticeAcknowledgedAt);
  const setUserProfileState = useAuthStore((s) => s.setUserProfileState);
  const [isUpdatingPrivacy, setIsUpdatingPrivacy] = useState(false);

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

  return (
    <div className="space-y-2">
      <SettingsSwitchRow
        label="Share data for testing purposes"
        description="Allow anonymized workspace prompts and quality signals to help evaluate WikiMe retrieval accuracy."
        checked={shareTestingData}
        disabled={isUpdatingPrivacy}
        onToggle={() => {
          void handleToggleTestingData();
        }}
      />
      <p className="text-xs text-[var(--text-muted)] tabular-nums">
        Privacy notice status: {formatAcknowledgedTimestamp(privacyNoticeAcknowledgedAt)}
      </p>
    </div>
  );
}

/**
 * `/settings/privacy` view managing testing data sharing and temporary chat mode.
 */
export function PrivacySettingsView() {
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const setIncognitoMode = useUIStore((s) => s.setIncognitoMode);

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] font-sans">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Privacy
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Manage testing data sharing preferences and temporary chat behavior.
          </p>
        </header>

        <section aria-labelledby="privacy-testing-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <ShieldCheck
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="privacy-testing-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Privacy testing data
            </h2>
          </div>

          <div className="pt-4 divide-y divide-[var(--border-hairline)]">
            <div className="pb-3">
              <TestingDataPrivacyControl />
            </div>

            <SettingsSwitchRow
              label="Temporary chat mode"
              description="Keep new chat turns out of persisted conversation history for this session."
              checked={isIncognitoMode}
              onToggle={() => setIncognitoMode(!isIncognitoMode)}
            />
          </div>
        </section>
      </div>
    </div>
  );
}

export default PrivacySettingsView;
