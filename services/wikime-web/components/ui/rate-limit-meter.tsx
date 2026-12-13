'use client';

import type { ComponentProps, ReactNode } from 'react';
import { Fmt } from '@/components/ui/rate-limit-meter-utils/fmt';
import { enterFade, growIn } from '@/components/ui/rate-limit-meter-utils/motion';
import { radius, surface } from '@/components/ui/rate-limit-meter-utils/styles';
import { cn } from '@/lib/utils';

function toDate(value: Date | string | number): Date {
  return value instanceof Date ? value : new Date(value);
}

export type RateLimitMeterProps = Omit<ComponentProps<'div'>, 'children'> & {
  limit: number;
  remaining: number;
  resetAt?: Date | string | number;
  /** Length of the window in seconds. Enables the burn-rate projection. */
  windowSeconds?: number;
  now?: Date | string | number;
  label?: ReactNode;
  remainingLabel?: ReactNode;
  resetsLabel?: ReactNode;
  exhaustedLabel?: ReactNode;
  /** Warning when the projection says the quota will not last. */
  projectionLabel?: ReactNode;
};

/**
 * A quota and the window it resets in.
 *
 * Shows remaining quota first in `text-2xl` alongside reset countdown and an elapsed-window
 * marker on a `role="meter"` track (`green -> amber -> destructive`).
 */
function RateLimitMeter({
  limit,
  remaining,
  resetAt,
  windowSeconds,
  now,
  label = 'Rate limit',
  remainingLabel = 'remaining',
  resetsLabel = 'resets',
  exhaustedLabel = 'Quota exhausted',
  projectionLabel = 'On the current rate this window runs out before it resets.',
  className,
  ...props
}: RateLimitMeterProps) {
  const reference = now !== undefined ? toDate(now) : new Date();
  const resetDate = resetAt !== undefined ? toDate(resetAt) : undefined;
  const safeLimit = Number.isFinite(limit) ? Math.max(0, limit) : 0;
  const safeRemaining = Number.isFinite(remaining)
    ? Math.max(0, Math.min(safeLimit, remaining))
    : 0;
  const used = Math.max(0, safeLimit - safeRemaining);
  const share = safeLimit > 0 ? safeRemaining / safeLimit : 0;
  const exhausted = safeLimit === 0 || safeRemaining <= 0;

  const secondsLeft = resetDate ? (resetDate.getTime() - reference.getTime()) / 1000 : undefined;
  const elapsedShare =
    windowSeconds && secondsLeft !== undefined
      ? Math.min(1, Math.max(0.0001, (windowSeconds - secondsLeft) / windowSeconds))
      : undefined;

  const willExhaust = elapsedShare !== undefined && !exhausted && used / elapsedShare > safeLimit;

  const tone = exhausted
    ? 'var(--destructive)'
    : share < 0.15 || willExhaust
      ? 'var(--amber)'
      : 'var(--green)';

  return (
    <div
      data-slot="rate-limit-meter"
      data-exhausted={exhausted ? 'true' : 'false'}
      className={cn(enterFade, surface, radius.surface, 'flex flex-col gap-2 p-4', className)}
      {...props}
    >
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-muted-foreground text-xs font-medium">{label}</span>
        {resetDate ? (
          <span className="text-muted-foreground ms-auto text-xs">
            {resetsLabel} <Fmt type="relative" value={resetDate} now={reference} />
          </span>
        ) : null}
      </div>

      <p className="flex items-baseline gap-1.5">
        <span className="text-2xl font-semibold tabular-nums" style={{ color: tone }}>
          <Fmt type="number" value={safeRemaining} animate />
        </span>
        <span className="text-muted-foreground text-xs tabular-nums">
          / <Fmt type="number" value={safeLimit} /> {remainingLabel}
        </span>
      </p>

      <div
        role="meter"
        aria-valuenow={safeRemaining}
        aria-valuemin={0}
        aria-valuemax={safeLimit}
        aria-label={typeof label === 'string' ? label : undefined}
        className="bg-secondary relative h-1.5 w-full overflow-hidden rounded-full"
      >
        <div
          className={cn(growIn, 'h-full transition-[width] duration-300')}
          style={{ width: `${share * 100}%`, background: tone }}
        />
        {elapsedShare !== undefined ? (
          <span
            aria-hidden="true"
            className="bg-foreground/40 absolute inset-y-0 w-px"
            style={{ insetInlineStart: `${(1 - elapsedShare) * 100}%` }}
          />
        ) : null}
      </div>

      {exhausted ? (
        <p className="text-xs text-[var(--destructive-soft-foreground)]">{exhaustedLabel}</p>
      ) : willExhaust ? (
        <p className="text-[var(--amber-soft-foreground)] text-xs">{projectionLabel}</p>
      ) : null}
    </div>
  );
}

export { RateLimitMeter };
export default RateLimitMeter;
