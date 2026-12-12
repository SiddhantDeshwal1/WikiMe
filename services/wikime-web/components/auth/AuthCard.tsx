'use client';

import React, { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import Link from 'next/link';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { cn } from '@/lib/utils';

export const AUTH_INPUT_CLASS =
  'w-full min-h-[44px] h-11 rounded-[6px] border border-[#333333] bg-black px-3.5 text-sm text-white placeholder:text-[#737373] caret-white focus:border-[#666666] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 aria-[invalid=true]:border-[#e5484d] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed';

export const AUTH_PASSWORD_INPUT_CLASS =
  'w-full min-h-[44px] h-11 rounded-[6px] border border-[#333333] bg-black pl-3.5 pr-12 text-sm text-white placeholder:text-[#737373] caret-white focus:border-[#666666] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 aria-[invalid=true]:border-[#e5484d] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none disabled:opacity-50 disabled:cursor-not-allowed';

export const AUTH_PRIMARY_BTN_CLASS =
  'w-full min-h-[44px] h-11 rounded-[6px] bg-[#ededed] hover:bg-white text-black font-medium text-sm transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed] focus-visible:ring-offset-2 focus-visible:ring-offset-[#121212] disabled:opacity-50 disabled:cursor-not-allowed';

export const AUTH_SECONDARY_BTN_CLASS =
  'w-full min-h-[44px] h-11 px-4 rounded-[6px] bg-transparent hover:bg-white/[0.05] border border-[#333333] hover:border-[#555555] text-white font-medium text-sm transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#121212] disabled:opacity-50 disabled:cursor-not-allowed';

export const AUTH_PROVIDER_BTN_CLASS =
  'w-full min-h-[44px] h-11 px-4 rounded-[6px] bg-[#1a1a1a] hover:bg-[#222222] border border-[#333333] hover:border-[#555555] text-white font-medium text-sm transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none flex items-center justify-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed]/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#121212] disabled:opacity-50 disabled:cursor-not-allowed';

export const AUTH_INLINE_LINK_CLASS =
  'font-medium text-white underline underline-offset-4 decoration-[#555555] hover:decoration-white transition-[color,text-decoration-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed] focus-visible:ring-offset-2 focus-visible:ring-offset-[#121212] rounded-[4px]';

export const AUTH_ERROR_BOX_CLASS =
  'mb-5 p-3 rounded-[6px] bg-[#e5484d]/10 border border-[#e5484d]/30 text-[#f2a2a5] text-xs leading-4 flex items-start gap-2';

export const AUTH_SUCCESS_BOX_CLASS =
  'mb-5 p-3 rounded-[6px] bg-[#4cc38a]/10 border border-[#4cc38a]/30 text-[#4cc38a] text-xs leading-4 flex items-start gap-2';

const HEIGHT_TRANSITION_FALLBACK_MS = 240;
const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect;

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined') return true;
  return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
}

export interface AuthCardProps {
  children: React.ReactNode;
  className?: string;
}

export function AuthCard({ children, className }: AuthCardProps) {
  return (
    <div
      className={cn(
        'w-full max-w-[400px] bg-[#121212] border border-[#222222] rounded-[12px] p-6 sm:p-8 shadow-[0_10px_40px_rgba(0,0,0,0.8)] text-white wm-auth-card-in',
        className,
      )}
    >
      {children}
    </div>
  );
}

export interface AuthCardLogoProps {
  className?: string;
}

export function AuthCardLogo({ className }: AuthCardLogoProps) {
  return (
    <div
      className={cn(
        'w-11 h-11 rounded-full bg-[#111111] border border-[#333333] flex items-center justify-center mb-3 shrink-0',
        className,
      )}
    >
      <WikiMeMark size={20} className="text-white" />
    </div>
  );
}

export interface AuthCardFooterProps {
  className?: string;
}

export function AuthCardFooter({ className }: AuthCardFooterProps) {
  return (
    <div className={cn('mt-4 flex justify-center', className)}>
      <Link
        href="/"
        className="inline-flex min-h-[44px] items-center justify-center rounded-[6px] px-3 text-xs font-medium text-[#888888] hover:text-white transition-colors duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#ededed] focus-visible:ring-offset-2 focus-visible:ring-offset-[#121212]"
      >
        Back to WikiMe
      </Link>
    </div>
  );
}

export interface AuthStepHeightProps {
  stepKey: string;
  children: React.ReactNode;
}

export function AuthStepHeight({ stepKey, children }: AuthStepHeightProps) {
  const outerRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const settledHeightRef = useRef<number>(0);
  const prevStepKeyRef = useRef<string>(stepKey);
  const isAnimatingRef = useRef<boolean>(false);
  const timeoutRef = useRef<number | null>(null);
  const rafRef = useRef<number | null>(null);

  const clearTimers = useCallback(() => {
    if (typeof window === 'undefined') return;
    if (timeoutRef.current !== null) {
      window.clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const releaseHeight = useCallback(() => {
    clearTimers();
    isAnimatingRef.current = false;
    const outerEl = outerRef.current;
    const innerEl = innerRef.current;
    if (outerEl) {
      outerEl.style.height = '';
      outerEl.style.overflow = '';
    }
    if (innerEl) {
      const nextHeight = innerEl.getBoundingClientRect().height;
      if (nextHeight > 0) {
        settledHeightRef.current = nextHeight;
      }
    }
  }, [clearTimers]);

  useEffect(() => {
    const innerEl = innerRef.current;
    if (!innerEl || typeof ResizeObserver === 'undefined') return;

    const initialHeight = innerEl.getBoundingClientRect().height;
    if (!isAnimatingRef.current && initialHeight > 0) {
      settledHeightRef.current = initialHeight;
    }

    const observer = new ResizeObserver((entries) => {
      if (isAnimatingRef.current) return;
      const entry = entries[0];
      const nextHeight =
        entry?.borderBoxSize?.[0]?.blockSize ??
        entry?.contentRect?.height ??
        innerEl.getBoundingClientRect().height;
      if (nextHeight > 0) {
        settledHeightRef.current = nextHeight;
      }
    });

    observer.observe(innerEl);

    return () => {
      observer.disconnect();
    };
  }, []);

  useIsomorphicLayoutEffect(() => {
    const outerEl = outerRef.current;
    const innerEl = innerRef.current;

    if (prevStepKeyRef.current === stepKey) {
      if (innerEl && typeof ResizeObserver !== 'undefined') {
        const initialHeight = innerEl.getBoundingClientRect().height;
        if (initialHeight > 0) {
          settledHeightRef.current = initialHeight;
        }
      }
      return;
    }

    prevStepKeyRef.current = stepKey;

    if (!outerEl || !innerEl || typeof ResizeObserver === 'undefined' || prefersReducedMotion()) {
      releaseHeight();
      return;
    }

    const fromHeight = isAnimatingRef.current
      ? outerEl.getBoundingClientRect().height
      : settledHeightRef.current;
    const toHeight = innerEl.getBoundingClientRect().height;

    if (fromHeight <= 0 || toHeight <= 0 || Math.abs(fromHeight - toHeight) < 1) {
      releaseHeight();
      return;
    }

    clearTimers();
    isAnimatingRef.current = true;
    outerEl.style.height = `${fromHeight}px`;
    outerEl.style.overflow = 'hidden';

    // Commit starting height before transitioning to the target step height.
    void outerEl.getBoundingClientRect();

    rafRef.current = window.requestAnimationFrame(() => {
      rafRef.current = null;
      if (!outerRef.current) return;
      outerRef.current.style.height = `${toHeight}px`;
    });

    timeoutRef.current = window.setTimeout(() => {
      releaseHeight();
    }, HEIGHT_TRANSITION_FALLBACK_MS);
  }, [stepKey, clearTimers, releaseHeight]);

  useEffect(() => {
    return () => {
      clearTimers();
    };
  }, [clearTimers]);

  const handleTransitionEnd = (e: React.TransitionEvent<HTMLDivElement>) => {
    if (e.target === outerRef.current && e.propertyName === 'height') {
      releaseHeight();
    }
  };

  return (
    <div ref={outerRef} className="wm-auth-height-wrap" onTransitionEnd={handleTransitionEnd}>
      <div ref={innerRef}>{children}</div>
    </div>
  );
}
