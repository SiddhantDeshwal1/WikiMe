'use client';

import { useEffect, type RefObject } from 'react';

const DEFAULT_MAX_OFFSET = 18;
const IDLE_RESET_MS = 120;
const SPRING_DURATION_MS = 280;
const SPRING_TRANSITION = `transform ${SPRING_DURATION_MS}ms cubic-bezier(0.22, 1, 0.36, 1)`;

export interface UseElasticOverscrollOptions<U extends HTMLElement = HTMLElement> {
  /** Optional inner content element to translate while reading scroll bounds on `ref`. */
  targetRef?: RefObject<U | null>;
  /** Set false when the container is unmounted/closed (e.g. inside a closed portal drawer). */
  enabled?: boolean;
  /** Maximum rubber-band displacement in pixels (default 18). */
  maxOffset?: number;
}

function resolveScrollContainer(element: HTMLElement): HTMLElement {
  const style = window.getComputedStyle(element);
  if (
    style.overflowY === 'auto' ||
    style.overflowY === 'scroll' ||
    element.scrollHeight > element.clientHeight
  ) {
    return element;
  }

  let parent = element.parentElement;
  while (parent) {
    const parentStyle = window.getComputedStyle(parent);
    if (
      parentStyle.overflowY === 'auto' ||
      parentStyle.overflowY === 'scroll' ||
      parent.scrollHeight > parent.clientHeight
    ) {
      return parent;
    }
    parent = parent.parentElement;
  }

  return element;
}

function clampDamped(rawPull: number, maxOffset: number): number {
  if (rawPull === 0) return 0;
  const magnitude = maxOffset * (1 - Math.exp(-Math.abs(rawPull) / 48));
  const clamped = Math.min(maxOffset, magnitude);
  return Math.sign(rawPull) * clamped;
}

/**
 * Adds a passive-safe damped rubber-band overscroll effect at top/bottom scroll boundaries.
 * No-ops under `prefers-reduced-motion: reduce` and cleans up all listeners/timers on unmount.
 */
export function useElasticOverscroll<T extends HTMLElement, U extends HTMLElement = HTMLElement>(
  ref: RefObject<T | null>,
  options?: UseElasticOverscrollOptions<U>,
): void {
  const targetRef = options?.targetRef;
  const enabled = options?.enabled ?? true;
  const maxOffset = options?.maxOffset ?? DEFAULT_MAX_OFFSET;

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return;
    const baseEl = ref.current;
    if (!baseEl) return;

    const targetEl = targetRef?.current ?? baseEl;
    const scrollEl = targetRef?.current ? baseEl : resolveScrollContainer(baseEl);

    const motionQuery =
      typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null;

    let reducedMotion = motionQuery?.matches ?? false;
    let rawPull = 0;
    let lastTouchY: number | null = null;
    let idleTimer: ReturnType<typeof setTimeout> | null = null;
    let cleanupTimer: ReturnType<typeof setTimeout> | null = null;

    const clearTimers = () => {
      if (idleTimer !== null) {
        clearTimeout(idleTimer);
        idleTimer = null;
      }
      if (cleanupTimer !== null) {
        clearTimeout(cleanupTimer);
        cleanupTimer = null;
      }
    };

    const clearStyles = () => {
      targetEl.style.transform = '';
      targetEl.style.transition = '';
    };

    const springBack = () => {
      clearTimers();
      if (rawPull === 0) {
        clearStyles();
        return;
      }
      rawPull = 0;
      targetEl.style.transition = SPRING_TRANSITION;
      targetEl.style.transform = 'translate3d(0, 0px, 0)';
      cleanupTimer = setTimeout(() => {
        cleanupTimer = null;
        if (rawPull === 0) {
          clearStyles();
        }
      }, SPRING_DURATION_MS + 20);
    };

    const applyPull = (nextRaw: number) => {
      rawPull = nextRaw;
      const offset = clampDamped(rawPull, maxOffset);
      targetEl.style.transition = 'none';
      targetEl.style.transform = `translate3d(0, ${offset.toFixed(2)}px, 0)`;
    };

    const isAtTop = () => scrollEl.scrollTop <= 0;
    const isAtBottom = () =>
      scrollEl.scrollTop + scrollEl.clientHeight >= scrollEl.scrollHeight - 1;

    const handleWheel = (e: WheelEvent) => {
      if (reducedMotion) return;
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.deltaY === 0) return;

      const pullingDownAtTop = e.deltaY < 0 && isAtTop();
      const pullingUpAtBottom = e.deltaY > 0 && isAtBottom();

      if (pullingDownAtTop || pullingUpAtBottom) {
        if (cleanupTimer !== null) {
          clearTimeout(cleanupTimer);
          cleanupTimer = null;
        }
        if (idleTimer !== null) {
          clearTimeout(idleTimer);
        }
        applyPull(rawPull + -e.deltaY * 0.35);
        idleTimer = setTimeout(springBack, IDLE_RESET_MS);
      } else if (rawPull !== 0) {
        springBack();
      }
    };

    const handleTouchStart = (e: TouchEvent) => {
      if (reducedMotion || e.touches.length === 0) return;
      clearTimers();
      lastTouchY = e.touches[0].clientY;
    };

    const handleTouchMove = (e: TouchEvent) => {
      if (reducedMotion || lastTouchY === null || e.touches.length === 0) return;
      const currentY = e.touches[0].clientY;
      const dy = currentY - lastTouchY;
      lastTouchY = currentY;
      if (dy === 0) return;

      const pullingDownAtTop = dy > 0 && isAtTop();
      const pullingUpAtBottom = dy < 0 && isAtBottom();

      if (pullingDownAtTop || pullingUpAtBottom) {
        applyPull(rawPull + dy * 0.45);
      } else if (rawPull !== 0) {
        // Allow reversing back toward zero smoothly while still overscrolled
        const nextRaw = rawPull + dy * 0.45;
        if (Math.sign(nextRaw) === Math.sign(rawPull)) {
          applyPull(nextRaw);
        } else {
          springBack();
        }
      }
    };

    const handleTouchEnd = () => {
      lastTouchY = null;
      if (rawPull !== 0) {
        springBack();
      }
    };

    const handleMotionChange = (e: MediaQueryListEvent) => {
      reducedMotion = e.matches;
      if (reducedMotion) {
        clearTimers();
        rawPull = 0;
        lastTouchY = null;
        clearStyles();
      }
    };

    scrollEl.addEventListener('wheel', handleWheel, { passive: true });
    scrollEl.addEventListener('touchstart', handleTouchStart, { passive: true });
    scrollEl.addEventListener('touchmove', handleTouchMove, { passive: true });
    scrollEl.addEventListener('touchend', handleTouchEnd, { passive: true });
    scrollEl.addEventListener('touchcancel', handleTouchEnd, { passive: true });
    motionQuery?.addEventListener?.('change', handleMotionChange);

    return () => {
      clearTimers();
      clearStyles();
      scrollEl.removeEventListener('wheel', handleWheel);
      scrollEl.removeEventListener('touchstart', handleTouchStart);
      scrollEl.removeEventListener('touchmove', handleTouchMove);
      scrollEl.removeEventListener('touchend', handleTouchEnd);
      scrollEl.removeEventListener('touchcancel', handleTouchEnd);
      motionQuery?.removeEventListener?.('change', handleMotionChange);
    };
  }, [enabled, maxOffset, ref, targetRef]);
}
