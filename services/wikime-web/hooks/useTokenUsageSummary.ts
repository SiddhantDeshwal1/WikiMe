'use client';

import { useContext, useMemo, useState } from 'react';
import { QueryClient, QueryClientContext, useQuery } from '@tanstack/react-query';
import { resolveTokenLimitWindows, type ResolvedTokenLimitWindows } from '@/components/ui/gauge';
import { fetchTokenUsage } from '@/lib/apiClient';
import type { TokenUsageResponseDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

export interface UseTokenUsageSummaryResult {
  data: TokenUsageResponseDTO | undefined;
  windows: ResolvedTokenLimitWindows;
  isLoading: boolean;
  isFetching: boolean;
  isError: boolean;
  error: Error | null;
  refetch: () => Promise<unknown>;
}

/**
 * Queries workspace token usage summary with safe fallback when rendered
 * in isolated unit tests lacking a QueryClientProvider.
 */
export function useTokenUsageSummary(): UseTokenUsageSummaryResult {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const workspaceId = useAuthStore((s) => s.workspaceId);

  const contextQueryClient = useContext(QueryClientContext);
  const [fallbackClient] = useState<QueryClient | null>(() =>
    contextQueryClient ? null : new QueryClient(),
  );
  const hasProvider = Boolean(contextQueryClient);

  const query = useQuery<TokenUsageResponseDTO>(
    {
      queryKey: ['token-usage', workspaceId, 365],
      queryFn: ({ signal }) => fetchTokenUsage(365, signal),
      enabled: isAuthenticated && hasProvider,
      staleTime: 5 * 60 * 1000,
    },
    contextQueryClient ?? fallbackClient ?? undefined,
  );

  const windows = useMemo(() => resolveTokenLimitWindows(query.data), [query.data]);

  return {
    data: query.data,
    windows,
    isLoading: hasProvider ? query.isLoading : false,
    isFetching: hasProvider ? query.isFetching : false,
    isError: hasProvider ? query.isError : false,
    error: query.error ?? null,
    refetch: query.refetch,
  };
}

export default useTokenUsageSummary;
