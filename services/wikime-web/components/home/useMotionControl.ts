'use client';

import { useEffect, useState, type RefObject } from 'react';

export interface MotionControlState {
  isReducedMotion: boolean;
  isInViewport: boolean;
  isTabVisible: boolean;
  isPaused: boolean;
}

/**
 * Coordinates decorative motion across reduced-motion preferences, off-screen
 * IntersectionObserver state, document tab visibility, and explicit user pause.
 */
export function useMotionControl(
  containerRef: RefObject<HTMLElement | null>,
  userPaused: boolean,
): MotionControlState {
  const [isReducedMotion, setIsReducedMotion] = useState(false);
  const [isInViewport, setIsInViewport] = useState(true);
  const [isTabVisible, setIsTabVisible] = useState(true);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return;
    }
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const sync = () => setIsReducedMotion(mq.matches);
    sync();
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', sync);
      return () => mq.removeEventListener('change', sync);
    }
    mq.addListener(sync);
    return () => mq.removeListener(sync);
  }, []);

  useEffect(() => {
    if (typeof document === 'undefined') {
      return;
    }
    const onVisibilityChange = () => {
      setIsTabVisible(document.visibilityState !== 'hidden');
    };
    onVisibilityChange();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => document.removeEventListener('visibilitychange', onVisibilityChange);
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (entry) {
          setIsInViewport(entry.isIntersecting);
        }
      },
      { rootMargin: '120px 0px' },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [containerRef]);

  const isPaused = isReducedMotion || !isInViewport || !isTabVisible || userPaused;

  return {
    isReducedMotion,
    isInViewport,
    isTabVisible,
    isPaused,
  };
}
