'use client';

import { useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';

export interface AnimatedPriceProps {
  value: string;
  srLabel: string;
  direction: 'up' | 'down';
  className?: string;
}

interface PriceTransitionState {
  current: string;
  previous: string | null;
  revision: number;
}

const ANIMATION_CLEANUP_MS = 340;

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function splitCurrencyPrefix(text: string): { prefix: string; body: string } {
  const match = /^([^0-9]+)(.+)$/.exec(text);
  if (!match) {
    return { prefix: '', body: text };
  }
  return { prefix: match[1] ?? '', body: match[2] ?? '' };
}

export function AnimatedPrice({ value, srLabel, direction, className }: AnimatedPriceProps) {
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastCommittedRef = useRef<string>(value);

  const [transition, setTransition] = useState<PriceTransitionState>(() => ({
    current: value,
    previous: null,
    revision: 0,
  }));

  useEffect(() => {
    if (value === lastCommittedRef.current) {
      return;
    }

    const previous = lastCommittedRef.current;
    lastCommittedRef.current = value;

    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    if (prefersReducedMotion()) {
      setTransition((prev) => ({
        current: value,
        previous: null,
        revision: prev.revision + 1,
      }));
      return;
    }

    setTransition((prev) => ({
      current: value,
      previous,
      revision: prev.revision + 1,
    }));

    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      setTransition((prev) => ({
        ...prev,
        previous: null,
      }));
    }, ANIMATION_CLEANUP_MS);
  }, [value]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  const isAnimating = transition.previous !== null && transition.previous !== transition.current;

  const inClass = direction === 'up' ? 'wm-home-digit-in-up' : 'wm-home-digit-in-down';
  const outClass = direction === 'up' ? 'wm-home-digit-out-up' : 'wm-home-digit-out-down';

  const currParts = splitCurrencyPrefix(transition.current);
  const prevParts = transition.previous ? splitCurrencyPrefix(transition.previous) : null;

  const hasSharedPrefix =
    Boolean(prevParts) && currParts.prefix.length > 0 && prevParts?.prefix === currParts.prefix;

  const activePrefix = hasSharedPrefix ? currParts.prefix : '';
  const currBody = hasSharedPrefix ? currParts.body : transition.current;
  const prevBody =
    isAnimating && transition.previous
      ? hasSharedPrefix && prevParts
        ? prevParts.body
        : transition.previous
      : null;

  const exitingPrefix =
    prevBody !== null && prevBody.length > currBody.length
      ? prevBody.slice(0, prevBody.length - currBody.length)
      : '';

  return (
    <span className={cn('inline-flex items-baseline tabular-nums', className)}>
      <span className="sr-only">{srLabel}</span>
      <span
        aria-hidden="true"
        className="inline-flex items-baseline whitespace-nowrap transition-[width] duration-[280ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
      >
        {activePrefix ? <span className="inline-block">{activePrefix}</span> : null}
        <span className="relative inline-flex items-baseline">
          {exitingPrefix ? (
            <span className="pointer-events-none absolute top-0 bottom-0 left-0 inline-flex items-baseline overflow-hidden">
              {Array.from(exitingPrefix).map((ch, idx) => (
                <span
                  key={`exit-${transition.revision}-${idx}-${ch}`}
                  className={cn('inline-block', outClass)}
                >
                  {ch}
                </span>
              ))}
            </span>
          ) : null}
          {Array.from(currBody).map((currChar, idx) => {
            const slotFromRight = currBody.length - 1 - idx;
            const prevIdx = prevBody !== null ? prevBody.length - 1 - slotFromRight : -1;
            const prevChar = prevBody !== null && prevIdx >= 0 ? prevBody[prevIdx] : null;
            const isChanged = isAnimating && prevChar !== currChar;

            if (!isChanged) {
              return (
                <span key={`slot-${slotFromRight}`} className="inline-block">
                  {currChar}
                </span>
              );
            }

            return (
              <span
                key={`slot-${slotFromRight}`}
                className="relative inline-flex items-baseline justify-center overflow-hidden"
              >
                <span className="invisible select-none">{currChar}</span>
                {prevChar !== null ? (
                  <span
                    key={`out-${transition.revision}-${slotFromRight}-${prevChar}`}
                    className={cn('absolute inset-0 flex items-baseline justify-center', outClass)}
                  >
                    {prevChar}
                  </span>
                ) : null}
                <span
                  key={`in-${transition.revision}-${slotFromRight}-${currChar}`}
                  className={cn('absolute inset-0 flex items-baseline justify-center', inClass)}
                >
                  {currChar}
                </span>
              </span>
            );
          })}
        </span>
      </span>
    </span>
  );
}
