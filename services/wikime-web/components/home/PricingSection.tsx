'use client';

import { useRef, useState, type KeyboardEvent } from 'react';
import Link from 'next/link';
import { Check } from 'lucide-react';
import { cn } from '@/lib/utils';
import { AnimatedPrice } from './AnimatedPrice';
import {
  PRICING_COPY,
  PRICING_TIERS,
  WIKIME_CAPABILITIES_LIST,
  formatUsdFromCents,
  getAnnualChargeCents,
  getDisplayMonthlyCents,
  type BillingCycle,
} from './homeConfig';

export interface PricingSectionProps {
  isAuthenticated: boolean;
}

export function PricingSection({ isAuthenticated }: PricingSectionProps) {
  const [billing, setBilling] = useState<BillingCycle>('monthly');
  const monthlyBtnRef = useRef<HTMLButtonElement>(null);
  const yearlyBtnRef = useRef<HTMLButtonElement>(null);

  const handleSelectorKeyDown = (event: KeyboardEvent<HTMLButtonElement>, cycle: BillingCycle) => {
    if (event.key === 'ArrowRight' && cycle === 'monthly') {
      event.preventDefault();
      setBilling('yearly');
      yearlyBtnRef.current?.focus();
    } else if (event.key === 'ArrowLeft' && cycle === 'yearly') {
      event.preventDefault();
      setBilling('monthly');
      monthlyBtnRef.current?.focus();
    }
  };

  return (
    <section
      id="pricing"
      aria-labelledby="pricing-heading"
      className="mx-auto w-full max-w-[1272px] scroll-mt-36 px-5 py-20 sm:px-8 sm:py-28 md:scroll-mt-24"
    >
      <div className="mx-auto max-w-[660px] text-center">
        <p className="text-[13px] font-medium tracking-[0.02em] text-[#5c5b57]">
          {PRICING_COPY.eyebrow}
        </p>
        <h2
          id="pricing-heading"
          className="wm-home-serif mt-3 text-[36px] leading-[1.08] font-normal tracking-[-0.02em] text-[#121212] sm:text-[46px] lg:text-[52px]"
        >
          {PRICING_COPY.titleLine1}{' '}
          <em className="font-normal italic">{PRICING_COPY.titleLine2}</em>
        </h2>
        <p className="mx-auto mt-4 max-w-[540px] text-[16px] leading-[1.55] text-[#5c5b57] sm:text-[17px]">
          {PRICING_COPY.subtitle}
        </p>

        <div className="mt-8 flex flex-col items-center">
          <div
            role="group"
            aria-label="Billing cycle"
            className="relative inline-grid grid-cols-2 rounded-full border border-[#121212]/10 bg-[#ebe9e4] p-1"
          >
            <span
              aria-hidden="true"
              className={cn(
                'pointer-events-none absolute top-1 bottom-1 left-1 w-[calc(50%-4px)] rounded-full bg-white shadow-[0_2px_8px_rgba(18,18,18,0.08)] transition-transform duration-[280ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                billing === 'yearly' ? 'translate-x-full' : 'translate-x-0',
              )}
            />
            <button
              ref={monthlyBtnRef}
              type="button"
              aria-pressed={billing === 'monthly'}
              onClick={() => setBilling('monthly')}
              onKeyDown={(event) => handleSelectorKeyDown(event, 'monthly')}
              className={cn(
                'relative z-10 inline-flex items-center justify-center rounded-full px-4 py-2 text-[14px] font-medium whitespace-nowrap transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#ebe9e4] sm:px-5',
                billing === 'monthly' ? 'text-[#121212]' : 'text-[#5c5b57] hover:text-[#121212]',
              )}
            >
              Monthly
            </button>
            <button
              ref={yearlyBtnRef}
              type="button"
              aria-pressed={billing === 'yearly'}
              onClick={() => setBilling('yearly')}
              onKeyDown={(event) => handleSelectorKeyDown(event, 'yearly')}
              className={cn(
                'relative z-10 inline-flex items-center justify-center gap-2 rounded-full px-4 py-2 text-[14px] font-medium whitespace-nowrap transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#ebe9e4] sm:px-5',
                billing === 'yearly' ? 'text-[#121212]' : 'text-[#5c5b57] hover:text-[#121212]',
              )}
            >
              <span>Yearly</span>
              <span
                className={cn(
                  'rounded-full px-2 py-0.5 text-[11px] leading-tight font-medium transition-colors duration-150 motion-reduce:transition-none',
                  billing === 'yearly'
                    ? 'bg-[#ebe9e4] text-[#121212]'
                    : 'bg-white/80 text-[#121212]',
                )}
              >
                {PRICING_COPY.yearlySavingsBadge}
              </span>
            </button>
          </div>

          <p className="mt-3 text-center text-[13px] text-[#5c5b57]">{PRICING_COPY.disclosure}</p>
        </div>
      </div>

      <div className="mx-auto mt-10 grid max-w-[1180px] grid-cols-1 gap-6 sm:mt-12 md:grid-cols-3">
        {PRICING_TIERS.map((tier) => {
          const displayMonthlyCents = getDisplayMonthlyCents(tier.monthlyCents, billing);
          const formattedMonthly = formatUsdFromCents(displayMonthlyCents);
          const formattedAnnual = formatUsdFromCents(getAnnualChargeCents(tier.monthlyCents));
          const priceSrLabel =
            billing === 'yearly'
              ? `${tier.name}: ${formattedMonthly} per month, ${formattedAnnual} billed yearly`
              : `${tier.name}: ${formattedMonthly} per month, billed monthly`;

          return (
            <article
              key={tier.id}
              aria-labelledby={`pricing-tier-${tier.id}`}
              className={cn(
                'flex h-full flex-col rounded-[28px] bg-white p-6 sm:p-8',
                tier.emphasized
                  ? 'border-2 border-[#1b1b1b] shadow-[0_22px_48px_-22px_rgba(18,18,18,0.22)]'
                  : 'border border-[#e5e2da] shadow-[0_8px_28px_-18px_rgba(18,18,18,0.12)]',
              )}
            >
              <div>
                <h3
                  id={`pricing-tier-${tier.id}`}
                  className="text-[22px] font-semibold tracking-[-0.02em] text-[#121212]"
                >
                  {tier.name}
                </h3>
                <p className="mt-2 text-[15px] leading-[1.5] text-[#5c5b57]">{tier.description}</p>
                <p className="mt-1.5 text-[13px] leading-[1.45] text-[#666560]">{tier.planNote}</p>
              </div>

              <div className="mt-6 flex min-h-[88px] flex-col justify-start sm:min-h-[96px]">
                <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
                  <AnimatedPrice
                    value={formattedMonthly}
                    srLabel={priceSrLabel}
                    direction={billing === 'yearly' ? 'down' : 'up'}
                    className="text-[44px] leading-none font-medium tracking-[-0.03em] text-[#121212] tabular-nums sm:text-[52px] lg:text-[56px]"
                  />
                  <span className="text-[15px] font-normal whitespace-nowrap text-[#5c5b57]">
                    / month
                  </span>
                </div>
                <p
                  key={billing}
                  className="wm-home-fade-copy mt-2.5 text-[13px] leading-[1.4] text-[#5c5b57]"
                >
                  {billing === 'yearly'
                    ? `${formattedAnnual} billed yearly`
                    : 'Billed monthly · illustrative only'}
                </p>
              </div>

              <div className="my-6 h-px w-full bg-[#ebe9e4]" aria-hidden="true" />

              <div>
                <p className="text-[13px] font-medium text-[#121212]">
                  {PRICING_COPY.capabilitiesHeading}
                </p>
                <ul className="mt-4 space-y-3">
                  {WIKIME_CAPABILITIES_LIST.map((capability) => (
                    <li key={capability} className="flex items-start gap-2.5">
                      <Check
                        className="mt-0.5 h-4 w-4 shrink-0 text-[#121212]"
                        aria-hidden="true"
                      />
                      <span className="text-[14px] leading-[1.45] text-[#454440]">
                        {capability}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="mt-auto pt-6">
                <button
                  type="button"
                  disabled
                  aria-disabled="true"
                  className={cn(
                    'w-full cursor-not-allowed rounded-full px-5 py-3 text-[14px] font-medium transition-colors motion-reduce:transition-none',
                    tier.emphasized
                      ? 'border border-[#1b1b1b]/15 bg-[#1b1b1b]/10 text-[#1b1b1b]/70'
                      : 'border border-[#e5e2da] bg-[#f3f1ec] text-[#5c5b57]',
                  )}
                >
                  {PRICING_COPY.cardButtonLabel}
                </button>
              </div>
            </article>
          );
        })}
      </div>

      <div className="mt-10 flex justify-center sm:mt-12">
        <Link
          href={isAuthenticated ? '/chat' : '/signup'}
          className="inline-flex items-center justify-center rounded-full bg-[#121212] px-7 py-3.5 text-[15px] font-medium text-[#fbfaf7] shadow-[0_8px_20px_-10px_rgba(18,18,18,0.45)] transition-colors duration-150 hover:bg-[#2a2a2a] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]"
        >
          {PRICING_COPY.bottomCtaLabel}
        </Link>
      </div>
    </section>
  );
}
