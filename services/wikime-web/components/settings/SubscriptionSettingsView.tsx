'use client';

import React from 'react';
import { CreditCard, ReceiptText } from 'lucide-react';
import { PRICING_COPY, PRICING_TIERS, formatUsdFromCents } from '@/components/home/homeConfig';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

/**
 * `/settings/subscription` view displaying workspace preview status, illustrative plans,
 * and an honest empty-state Invoices section (`#invoices`).
 */
export function SubscriptionSettingsView() {
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] font-sans">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Manage subscriptions
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Review your current workspace status, illustrative plan tiers, and billing history.
          </p>
        </header>

        {/* Current Workspace Preview Status */}
        <section aria-labelledby="subscription-status-heading" className={cardClass}>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-4 border-b border-[var(--border-hairline)]">
            <div className="flex items-center gap-2.5">
              <CreditCard
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <h2
                id="subscription-status-heading"
                className="text-base font-medium text-[var(--text-primary)]"
              >
                Current plan
              </h2>
            </div>
            <span className="inline-flex items-center self-start sm:self-auto rounded-full border border-[var(--accent-border)] bg-[var(--accent-soft)] px-2.5 py-0.5 text-xs font-medium text-[var(--accent-ring)]">
              Personal Preview
            </span>
          </div>

          <div className="pt-4 space-y-2">
            <p className="text-sm text-[var(--text-primary)]">
              Workspace <span className="font-medium">{workspaceName}</span> is active on{' '}
              <span className="font-medium">Personal Preview</span>.
            </p>
            <p className="text-xs text-[var(--text-secondary)]">
              Illustrative pricing — Billing &amp; self-serve checkout coming soon.
            </p>
          </div>
        </section>

        {/* Illustrative Plans */}
        <section aria-labelledby="subscription-plans-heading" className={cardClass}>
          <div className="pb-4 border-b border-[var(--border-hairline)] space-y-1">
            <h2
              id="subscription-plans-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Plans
            </h2>
            <p className="text-xs text-[var(--text-secondary)]">
              Illustrative pricing — Billing &amp; self-serve checkout coming soon
            </p>
          </div>

          <div className="pt-5 grid grid-cols-1 md:grid-cols-3 gap-4">
            {PRICING_TIERS.map((tier) => {
              const formattedPrice = formatUsdFromCents(tier.monthlyCents);
              return (
                <article
                  key={tier.id}
                  aria-labelledby={`subscription-tier-${tier.id}`}
                  className={cn(
                    'flex flex-col justify-between rounded-xl border p-4 bg-[var(--bg-raised)]',
                    tier.emphasized
                      ? 'border-[var(--border-strong)]'
                      : 'border-[var(--border-hairline)]',
                  )}
                >
                  <div className="space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <h3
                        id={`subscription-tier-${tier.id}`}
                        className="text-sm font-semibold text-[var(--text-primary)]"
                      >
                        {tier.name}
                      </h3>
                      {tier.emphasized ? (
                        <span className="rounded-full border border-[var(--border-strong)] bg-[var(--bg-card)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]">
                          Popular
                        </span>
                      ) : null}
                    </div>

                    <p className="text-2xl font-semibold tracking-tight text-[var(--text-primary)] tabular-nums">
                      {formattedPrice}
                      <span className="text-xs font-normal text-[var(--text-muted)]">/mo</span>
                    </p>

                    <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                      {tier.description}
                    </p>
                    <p className="text-[11px] text-[var(--text-muted)]">{tier.planNote}</p>
                  </div>

                  <button
                    type="button"
                    disabled
                    aria-disabled="true"
                    className="mt-4 w-full h-9 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] px-3 text-xs font-medium text-[var(--text-muted)] opacity-60 cursor-not-allowed"
                  >
                    {PRICING_COPY.cardButtonLabel}
                  </button>
                </article>
              );
            })}
          </div>
        </section>

        {/* Invoices */}
        <section
          id="invoices"
          aria-labelledby="subscription-invoices-heading"
          className={cn(cardClass, 'scroll-mt-6')}
        >
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <ReceiptText
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="subscription-invoices-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Invoices
            </h2>
          </div>

          <div className="pt-4">
            <p className="text-sm text-[var(--text-secondary)]">
              No invoices yet — billing history will appear here once paid plans launch.
            </p>
          </div>
        </section>
      </div>
    </div>
  );
}

export default SubscriptionSettingsView;
