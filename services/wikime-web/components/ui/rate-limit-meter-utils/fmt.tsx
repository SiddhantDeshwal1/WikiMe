'use client';

import * as React from 'react';

const NUMBER_FORMATTER = new Intl.NumberFormat('en-US');

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function toDate(value: Date | string | number): Date {
  return value instanceof Date ? value : new Date(value);
}

/** Formats concise relative time remaining until a future timestamp. */
export function formatRelativeTime(target: Date, now: Date): string {
  const targetMs = target.getTime();
  const nowMs = now.getTime();
  if (!Number.isFinite(targetMs) || !Number.isFinite(nowMs)) {
    return 'now';
  }

  const diffMs = targetMs - nowMs;
  if (diffMs <= 0) {
    return 'now';
  }

  const totalSeconds = Math.floor(diffMs / 1000);
  if (totalSeconds <= 0) {
    return 'now';
  }
  if (totalSeconds < 60) {
    return `in ${totalSeconds}s`;
  }

  const totalMinutes = Math.floor(totalSeconds / 60);
  const totalHours = Math.floor(totalMinutes / 60);
  const days = Math.floor(totalHours / 24);

  if (days > 0) {
    const remHours = totalHours % 24;
    return remHours > 0 ? `in ${days}d ${remHours}h` : `in ${days}d`;
  }

  if (totalHours > 0) {
    const remMinutes = totalMinutes % 60;
    return remMinutes > 0 ? `in ${totalHours}h ${remMinutes}m` : `in ${totalHours}h`;
  }

  const remSeconds = totalSeconds % 60;
  return remSeconds > 0 ? `in ${totalMinutes}m ${remSeconds}s` : `in ${totalMinutes}m`;
}

export type FmtProps =
  | {
      type: 'number';
      value: number;
      animate?: boolean;
      className?: string;
    }
  | {
      type: 'relative';
      value: Date | string | number;
      now?: Date | string | number;
      className?: string;
    };

function FmtNumber({
  value,
  animate = false,
  className,
}: {
  value: number;
  animate?: boolean;
  className?: string;
}) {
  const safeTarget = Number.isFinite(value) ? Math.round(value) : 0;
  const [displayValue, setDisplayValue] = React.useState(safeTarget);
  const currentRef = React.useRef(safeTarget);

  const canAnimate =
    animate &&
    typeof window !== 'undefined' &&
    typeof window.requestAnimationFrame === 'function' &&
    !prefersReducedMotion();

  React.useEffect(() => {
    if (!canAnimate) {
      currentRef.current = safeTarget;
      return;
    }

    const startValue = currentRef.current;
    if (startValue === safeTarget) {
      return;
    }

    const durationMs = 360;
    const startTime = typeof performance !== 'undefined' ? performance.now() : Date.now();
    let rafId = 0;

    const step = (timestamp: number) => {
      const nowTs =
        timestamp || (typeof performance !== 'undefined' ? performance.now() : Date.now());
      const elapsed = Math.max(0, nowTs - startTime);
      const progress = Math.min(1, elapsed / durationMs);
      const eased = 1 - Math.pow(1 - progress, 3);
      const nextValue = Math.round(startValue + (safeTarget - startValue) * eased);
      currentRef.current = nextValue;
      setDisplayValue(nextValue);

      if (progress < 1) {
        rafId = window.requestAnimationFrame(step);
      } else {
        currentRef.current = safeTarget;
        setDisplayValue(safeTarget);
      }
    };

    rafId = window.requestAnimationFrame(step);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [canAnimate, safeTarget]);

  const rendered = canAnimate ? displayValue : safeTarget;
  return <span className={className}>{NUMBER_FORMATTER.format(rendered)}</span>;
}

function FmtRelative({
  value,
  now,
  className,
}: {
  value: Date | string | number;
  now?: Date | string | number;
  className?: string;
}) {
  const [fallbackNow] = React.useState(() => new Date());
  const targetDate = toDate(value);
  const baseNow = now !== undefined ? toDate(now) : fallbackNow;

  return <span className={className}>{formatRelativeTime(targetDate, baseNow)}</span>;
}

/** Formats numbers with optional rAF smoothing or concise relative future countdowns. */
export function Fmt(props: FmtProps) {
  if (props.type === 'number') {
    return <FmtNumber value={props.value} animate={props.animate} className={props.className} />;
  }
  return <FmtRelative value={props.value} now={props.now} className={props.className} />;
}

export default Fmt;
