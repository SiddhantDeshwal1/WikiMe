'use client';

import dynamic from 'next/dynamic';
import { useEffect, useRef, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  clearWorkspaceAndSessionCaches,
  fetchConnectedIdentities,
  fetchTokenUsage,
  registerQueryClient,
} from '@/lib/apiClient';
import { registerSessionCacheClearer, useAuthStore } from '@/stores/authStore';

interface QueryProviderProps {
  children: React.ReactNode;
}

interface PersistedQueryEntry {
  queryKey: readonly unknown[];
  data: unknown;
  updatedAt: number;
}

const PERSISTED_CACHE_PREFIX = 'wikime_qcache:v1:';
const PERSISTED_CACHE_MAX_AGE_MS = 5 * 60 * 1000;
const PERSIST_DEBOUNCE_MS = 250;
const IDLE_PREFETCH_DELAY_MS = 400;

const PERSISTED_QUERY_ROOTS = new Set([
  'token-usage',
  'auth-identities',
  'conversations',
  'conflicts',
  'dead-reports',
]);

function getSessionCacheKey(userId: string, workspaceId: string): string {
  return `${PERSISTED_CACHE_PREFIX}${userId}:${workspaceId}`;
}

function isScopedWhitelistedQuery(
  queryKey: readonly unknown[],
  userId: string,
  workspaceId: string,
): boolean {
  if (!Array.isArray(queryKey) || queryKey.length === 0) {
    return false;
  }
  const root = queryKey[0];
  if (typeof root !== 'string' || !PERSISTED_QUERY_ROOTS.has(root)) {
    return false;
  }
  if (root === 'auth-identities') {
    return queryKey[1] === userId;
  }
  return queryKey[1] === workspaceId;
}

function clearAllPersistedQueryCaches(): void {
  if (typeof window === 'undefined') return;
  try {
    const keysToRemove: string[] = [];
    for (let i = 0; i < window.sessionStorage.length; i += 1) {
      const key = window.sessionStorage.key(i);
      if (key && key.startsWith(PERSISTED_CACHE_PREFIX)) {
        keysToRemove.push(key);
      }
    }
    for (const key of keysToRemove) {
      window.sessionStorage.removeItem(key);
    }
  } catch {
    // Ignore storage access restrictions
  }
}

function hydratePersistedQueries(
  queryClient: QueryClient,
  userId: string,
  workspaceId: string,
): void {
  if (typeof window === 'undefined') return;
  try {
    const raw = window.sessionStorage.getItem(getSessionCacheKey(userId, workspaceId));
    if (!raw) return;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return;

    const now = Date.now();
    for (const entry of parsed) {
      if (!entry || typeof entry !== 'object') continue;
      const candidate = entry as Partial<PersistedQueryEntry>;
      if (
        !Array.isArray(candidate.queryKey) ||
        candidate.data === undefined ||
        typeof candidate.updatedAt !== 'number' ||
        !Number.isFinite(candidate.updatedAt)
      ) {
        continue;
      }
      const age = now - candidate.updatedAt;
      if (age < 0 || age >= PERSISTED_CACHE_MAX_AGE_MS) {
        continue;
      }
      if (!isScopedWhitelistedQuery(candidate.queryKey, userId, workspaceId)) {
        continue;
      }
      const existing = queryClient.getQueryState(candidate.queryKey);
      if (
        !existing ||
        existing.data === undefined ||
        existing.dataUpdatedAt < candidate.updatedAt
      ) {
        queryClient.setQueryData(candidate.queryKey, candidate.data, {
          updatedAt: candidate.updatedAt,
        });
      }
    }
  } catch {
    // Ignore malformed or restricted sessionStorage
  }
}

function persistWhitelistedQueries(
  queryClient: QueryClient,
  userId: string,
  workspaceId: string,
): void {
  if (typeof window === 'undefined') return;
  const cacheKey = getSessionCacheKey(userId, workspaceId);
  const entries: PersistedQueryEntry[] = [];

  for (const query of queryClient.getQueryCache().getAll()) {
    if (
      query.state.status === 'success' &&
      query.state.data !== undefined &&
      query.state.dataUpdatedAt > 0 &&
      isScopedWhitelistedQuery(query.queryKey, userId, workspaceId)
    ) {
      entries.push({
        queryKey: query.queryKey,
        data: query.state.data,
        updatedAt: query.state.dataUpdatedAt,
      });
    }
  }

  try {
    if (entries.length === 0) {
      window.sessionStorage.removeItem(cacheKey);
    } else {
      window.sessionStorage.setItem(cacheKey, JSON.stringify(entries));
    }
  } catch {
    // Gracefully ignore QuotaExceededError or disabled sessionStorage
  }
}

const ReactQueryDevtools =
  process.env.NODE_ENV === 'development'
    ? dynamic(
        () =>
          import('@tanstack/react-query-devtools').then((mod) => ({
            default: mod.ReactQueryDevtools,
          })),
        { ssr: false },
      )
    : null;

export function QueryProvider({ children }: QueryProviderProps) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 2 * 60 * 1000,
            gcTime: 10 * 60 * 1000,
            refetchOnWindowFocus: false,
            refetchOnMount: true,
            retry: 1,
          },
        },
      }),
  );

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const userId = useAuthStore((s) => s.userId);
  const prevTenantRef = useRef<{ userId: string | null; workspaceId: string | null }>({
    userId,
    workspaceId,
  });

  useEffect(() => {
    registerQueryClient(queryClient);
    const unregisterStorageClearer = registerSessionCacheClearer(clearAllPersistedQueryCaches);
    return () => {
      unregisterStorageClearer();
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

  useEffect(() => {
    if (!isAuthenticated || !userId || !workspaceId) {
      return;
    }

    hydratePersistedQueries(queryClient, userId, workspaceId);

    let persistTimer: ReturnType<typeof setTimeout> | null = null;
    const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
      if (!event?.query || !isScopedWhitelistedQuery(event.query.queryKey, userId, workspaceId)) {
        return;
      }
      const shouldPersist =
        event.type === 'removed' ||
        (event.type === 'updated' && event.query.state.status === 'success');
      if (!shouldPersist) {
        return;
      }

      if (persistTimer !== null) {
        clearTimeout(persistTimer);
      }
      persistTimer = setTimeout(() => {
        persistTimer = null;
        persistWhitelistedQueries(queryClient, userId, workspaceId);
      }, PERSIST_DEBOUNCE_MS);
    });

    return () => {
      if (persistTimer !== null) {
        clearTimeout(persistTimer);
      }
      unsubscribe();
    };
  }, [isAuthenticated, queryClient, userId, workspaceId]);

  useEffect(() => {
    if (!isAuthenticated || !userId || !workspaceId) {
      return;
    }

    let cancelled = false;
    let idleId: number | null = null;

    const runPrefetch = () => {
      if (cancelled || !useAuthStore.getState().isAuthenticated) {
        return;
      }
      void queryClient.prefetchQuery({
        queryKey: ['token-usage', workspaceId, 365],
        queryFn: ({ signal }) => fetchTokenUsage(365, signal),
      });
      void queryClient.prefetchQuery({
        queryKey: ['auth-identities', userId],
        queryFn: () => fetchConnectedIdentities(),
      });
    };

    const timeoutId = window.setTimeout(() => {
      if (cancelled) return;
      if (typeof window.requestIdleCallback === 'function') {
        idleId = window.requestIdleCallback(runPrefetch, { timeout: 1000 });
      } else {
        runPrefetch();
      }
    }, IDLE_PREFETCH_DELAY_MS);

    return () => {
      cancelled = true;
      window.clearTimeout(timeoutId);
      if (idleId !== null && typeof window.cancelIdleCallback === 'function') {
        window.cancelIdleCallback(idleId);
      }
    };
  }, [isAuthenticated, queryClient, userId, workspaceId]);

  return (
    <QueryClientProvider client={queryClient}>
      {children}
      {ReactQueryDevtools && (
        <ReactQueryDevtools initialIsOpen={false} buttonPosition="bottom-left" />
      )}
    </QueryClientProvider>
  );
}

export default QueryProvider;
