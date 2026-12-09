'use client';

import { useLayoutEffect, useRef } from 'react';

/** Commit layout once, then move the canvas without scaling text or reflowing each frame. */
export function useCanvasMotion(expanded: boolean) {
  const ref = useRef<HTMLElement>(null);
  const previousLeft = useRef<number | null>(null);
  const animation = useRef<Animation | null>(null);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const left = element.offsetLeft;
    const transform = getComputedStyle(element).transform;
    const offset = transform === 'none' ? 0 : new DOMMatrixReadOnly(transform).m41;
    animation.current?.cancel();
    if (
      previousLeft.current !== null &&
      !matchMedia('(prefers-reduced-motion: reduce)').matches &&
      element.animate
    ) {
      const delta = previousLeft.current - left + offset;
      if (delta)
        animation.current = element.animate(
          [{ transform: `translateX(${delta}px)` }, { transform: 'translateX(0)' }],
          { duration: 240, easing: 'cubic-bezier(0.16, 1, 0.3, 1)' },
        );
    }
    previousLeft.current = left;
  }, [expanded]);
  useLayoutEffect(() => {
    const stop = () => {
      animation.current?.cancel();
      previousLeft.current = ref.current?.offsetLeft ?? null;
    };
    const preference = matchMedia('(prefers-reduced-motion: reduce)');
    window.addEventListener('resize', stop);
    preference.addEventListener('change', stop);
    return () => {
      stop();
      window.removeEventListener('resize', stop);
      preference.removeEventListener('change', stop);
    };
  }, []);
  return ref;
}
