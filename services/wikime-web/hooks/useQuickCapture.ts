'use client';

import { useCallback, useState } from 'react';
import { useIngest } from '@/hooks/useIngest';
import type { IngestBatchSubmitResponseDTO } from '@/lib/dtos';
import { isValidUrl } from '@/lib/utils';

export interface UseQuickCaptureOptions {
  onSuccess?: (data: IngestBatchSubmitResponseDTO) => void;
  onError?: (error: unknown) => void;
}

export function classifyQuickCaptureInput(rawInput: string): 'url' | 'note' {
  return isValidUrl(rawInput.trim()) ? 'url' : 'note';
}

/**
 * Quick capture hook routed directly through the canonical `useIngest` pipeline.
 * Never fires optimistic "Saved!" toasts prior to server 202 confirmation or fake mock responses.
 */
export function useQuickCapture(options?: UseQuickCaptureOptions) {
  const { submitIngest } = useIngest({ autoHydrate: false });
  const [isPending, setIsPending] = useState(false);
  const [isSuccess, setIsSuccess] = useState(false);
  const [isError, setIsError] = useState(false);
  const [error, setError] = useState<Error | null>(null);

  const capture = useCallback(
    async (rawInput: string, files?: File[]): Promise<IngestBatchSubmitResponseDTO | null> => {
      const trimmed = rawInput.trim();
      const hasFiles = (files?.length ?? 0) > 0;
      if (!trimmed && !hasFiles) return null;

      setIsPending(true);
      setIsSuccess(false);
      setIsError(false);
      setError(null);

      try {
        const res = await submitIngest({
          ...(trimmed ? { text: trimmed } : {}),
          ...(hasFiles ? { files } : {}),
        });
        setIsSuccess(true);
        options?.onSuccess?.(res);
        return res;
      } catch (err) {
        const normalized = err instanceof Error ? err : new Error('Failed to submit upload.');
        setIsError(true);
        setError(normalized);
        options?.onError?.(normalized);
        return null;
      } finally {
        setIsPending(false);
      }
    },
    [options, submitIngest],
  );

  return {
    capture,
    classify: classifyQuickCaptureInput,
    isPending,
    isSuccess,
    isError,
    error,
  };
}
