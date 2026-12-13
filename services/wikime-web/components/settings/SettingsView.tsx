'use client';

import React from 'react';
import { KeyRound, ShieldCheck } from 'lucide-react';
import { ConnectedAccountsSection } from '@/components/auth/ConnectedAccountsModal';
import { TestingDataPrivacyControl } from '@/components/settings/PrivacySettingsView';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

/**
 * `/settings` overview displaying Connected accounts and Privacy testing data controls.
 */
export function SettingsView() {
  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] font-sans">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Settings
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Manage your connected accounts and privacy testing data preferences.
          </p>
        </header>

        {/* Connected accounts */}
        <section aria-labelledby="settings-connected-heading" className={cardClass}>
          <div className="pb-3 border-b border-[var(--border-hairline)] space-y-1">
            <div className="flex items-center gap-2.5">
              <KeyRound
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <h2
                id="settings-connected-heading"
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

        {/* Privacy testing data */}
        <section aria-labelledby="settings-privacy-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <ShieldCheck
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="settings-privacy-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Privacy testing data
            </h2>
          </div>

          <div className="pt-4">
            <TestingDataPrivacyControl />
          </div>
        </section>
      </div>
    </div>
  );
}

export default SettingsView;
