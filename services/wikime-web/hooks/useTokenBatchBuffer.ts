'use client';

import { useCallback, useRef } from 'react';

export interface TokenBatchBuffer {
  scheduleTokenAppend: (token: string) => void;
  flushPendingTokens: () => void;
  cancelScheduledFlush: () => void;
  resetPendingTokens: () => void;
}

/**
 * Coalesces high-frequency SSE token chunks into one store append per animation frame
 * (with a 16ms timeout fallback when `requestAnimationFrame` is unavailable).
 */
export function useTokenBatchBuffer(appendTokenChunk: (chunk: string) => void): TokenBatchBuffer {
  const pendingTokensRef = useRef('');
  const flushScheduledRef = useRef<{ type: 'raf' | 'timeout'; id: number } | null>(null);

  const cancelScheduledFlush = useCallback(() => {
    const scheduled = flushScheduledRef.current;
    if (!scheduled) return;
    if (scheduled.type === 'raf' && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(scheduled.id);
    } else if (scheduled.type === 'timeout') {
      clearTimeout(scheduled.id);
    }
    flushScheduledRef.current = null;
  }, []);

  const resetPendingTokens = useCallback(() => {
    cancelScheduledFlush();
    pendingTokensRef.current = '';
  }, [cancelScheduledFlush]);

  const flushPendingTokens = useCallback(() => {
    cancelScheduledFlush();
    const chunk = pendingTokensRef.current;
    if (chunk) {
      pendingTokensRef.current = '';
      appendTokenChunk(chunk);
    }
  }, [appendTokenChunk, cancelScheduledFlush]);

  const scheduleTokenAppend = useCallback(
    (token: string) => {
      pendingTokensRef.current += token;
      if (flushScheduledRef.current) return;

      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        const id = window.requestAnimationFrame(() => {
          flushScheduledRef.current = null;
          const chunk = pendingTokensRef.current;
          if (chunk) {
            pendingTokensRef.current = '';
            appendTokenChunk(chunk);
          }
        });
        flushScheduledRef.current = { type: 'raf', id };
      } else {
        const id = setTimeout(() => {
          flushScheduledRef.current = null;
          const chunk = pendingTokensRef.current;
          if (chunk) {
            pendingTokensRef.current = '';
            appendTokenChunk(chunk);
          }
        }, 16) as unknown as number;
        flushScheduledRef.current = { type: 'timeout', id };
      }
    },
    [appendTokenChunk],
  );

  return {
    scheduleTokenAppend,
    flushPendingTokens,
    cancelScheduledFlush,
    resetPendingTokens,
  };
}
