'use client';

import { useEffect, useRef, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ReactQueryDevtools } from '@tanstack/react-query-devtools';
import { clearWorkspaceAndSessionCaches, registerQueryClient } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';

interface QueryProviderProps {
  children: React.ReactNode;
}

export function QueryProvider({ children }: QueryProviderProps) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 60 * 1000,
            gcTime: 5 * 60 * 1000,
            refetchOnWindowFocus: false,
            retry: 1,
          },
        },
      }),
  );

  const workspaceId = useAuthStore((s) => s.workspaceId);
  const userId = useAuthStore((s) => s.userId);
  const prevTenantRef = useRef<{ userId: string | null; workspaceId: string | null }>({
    userId,
    workspaceId,
  });

  useEffect(() => {
    registerQueryClient(queryClient);
    return () => {
      registerQueryClient(null);
    };
  }, [queryClient]);

  useEffect(() => {
    const prev = prevTenantRef.current;
    const tenantChanged =
      (prev.workspaceId !== null && prev.workspaceId !== workspaceId) ||
      (prev.userId !== null && prev.userId !== userId);
    prevTenantRef.current = { userId, workspaceId };

    if (tenantChanged) {
      clearWorkspaceAndSessionCaches();
    }
  }, [userId, workspaceId]);

  return (
    <QueryClientProvider client={queryClient}>
      {children}
      {process.env.NODE_ENV === 'development' && (
        <ReactQueryDevtools initialIsOpen={false} buttonPosition="bottom-left" />
      )}
    </QueryClientProvider>
  );
}

export default QueryProvider;
