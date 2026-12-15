'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import {
  AlertCircle,
  ArrowLeft,
  BookOpen,
  CornerDownLeft,
  ExternalLink,
  Loader2,
  MessageSquare,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { getConversation, getMemory, searchKnowledge } from '@/lib/apiClient';
import type { SearchResultDTO } from '@/lib/dtos';
import { toChatRouteId } from '@/lib/ingestDisplay';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export type SearchCategoryTab = 'All' | 'Memories' | 'Chats';

const TAB_TO_API_CATEGORY: Record<SearchCategoryTab, 'all' | 'memories' | 'chats'> = {
  All: 'all',
  Memories: 'memories',
  Chats: 'chats',
};

function formatScore(score?: number | null): string | null {
  if (typeof score !== 'number' || !Number.isFinite(score)) return null;
  const normalized = score > 1 && score <= 100 ? score / 100 : score;
  return normalized.toFixed(2);
}

function formatUpdatedAt(iso?: string | null): string {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  } catch {
    return iso;
  }
}

export function SearchModal() {
  const router = useRouter();
  const pathname = usePathname();

  const isSearchModalOpen = useUIStore((state) => state.isSearchModalOpen);
  const setSearchModalOpen = useUIStore((state) => state.setSearchModalOpen);
  const toggleSearchModal = useUIStore((state) => state.toggleSearchModal);

  const setConversationId = useChatStore((state) => state.setConversationId);
  const setMessages = useChatStore((state) => state.setMessages);
  const clearStreamBuffer = useChatStore((state) => state.clearStreamBuffer);
  const setStreaming = useChatStore((state) => state.setStreaming);
  const workspaceId = useAuthStore((state) => state.workspaceId);

  const [query, setQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [activeTab, setActiveTab] = useState<SearchCategoryTab>('All');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [selectedMemoryId, setSelectedMemoryId] = useState<string | null>(null);
  const [loadingChatId, setLoadingChatId] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(query.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [query]);

  // Global shortcut: Cmd/Ctrl + K
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        toggleSearchModal();
      }
    };

    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [toggleSearchModal]);

  // Reset and focus input whenever opened
  useEffect(() => {
    if (isSearchModalOpen) {
      setQuery('');
      setDebouncedQuery('');
      setSelectedIndex(0);
      setSelectedMemoryId(null);
      const timer = setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
      return () => clearTimeout(timer);
    }
  }, [isSearchModalOpen]);

  const apiCategory = TAB_TO_API_CATEGORY[activeTab];

  const searchQuery = useQuery({
    queryKey: ['search', debouncedQuery, apiCategory, workspaceId],
    queryFn: ({ signal }) =>
      searchKnowledge({ q: debouncedQuery, category: apiCategory, limit: 25 }, signal),
    enabled: isSearchModalOpen && debouncedQuery.length > 0,
  });

  const memoryDetailQuery = useQuery({
    queryKey: ['memory', selectedMemoryId, workspaceId],
    queryFn: ({ signal }) => getMemory(selectedMemoryId!, signal),
    enabled: isSearchModalOpen && Boolean(selectedMemoryId),
  });

  const results: SearchResultDTO[] = useMemo(
    () => searchQuery.data?.results ?? [],
    [searchQuery.data?.results],
  );

  useEffect(() => {
    setSelectedIndex(0);
  }, [activeTab, debouncedQuery]);

  const handleSelect = useCallback(
    async (item: SearchResultDTO) => {
      const isChat = item.category === 'chats' || Boolean(item.conversation_id && !item.item_id);
      if (isChat) {
        const conversationId = item.conversation_id || item.id;
        setLoadingChatId(conversationId);
        try {
          const detail = await getConversation(conversationId);
          const targetChatId = detail.chat_id ?? toChatRouteId(detail.id);
          setStreaming(false);
          clearStreamBuffer();
          setConversationId(detail.id, targetChatId);
          setMessages(Array.isArray(detail.messages) ? detail.messages : []);
          if (Array.isArray(detail.ingests) && detail.ingests.length > 0) {
            useIngestStore.getState().setDrafts(detail.ingests);
          }
          setSearchModalOpen(false);
          const targetPath = `/chat/${targetChatId}`;
          if (pathname !== targetPath) {
            router.push(targetPath);
          }
        } catch (err) {
          toast.error(err instanceof Error ? err.message : 'Unable to load conversation.');
        } finally {
          setLoadingChatId(null);
        }
        return;
      }

      const itemId = item.item_id || item.id;
      setSelectedMemoryId(itemId);
    },
    [
      clearStreamBuffer,
      pathname,
      router,
      setConversationId,
      setMessages,
      setSearchModalOpen,
      setStreaming,
    ],
  );

  const handleOpenInLibrary = (itemId: string) => {
    setSearchModalOpen(false);
    window.dispatchEvent(new CustomEvent('wikime:open-memory', { detail: { itemId } }));
  };

  const handleModalKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (selectedMemoryId) {
          setSelectedMemoryId(null);
        } else {
          setSearchModalOpen(false);
        }
        return;
      }

      if (selectedMemoryId || results.length === 0) return;

      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIndex((prev) => (prev + 1) % results.length);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIndex((prev) => (prev - 1 + results.length) % results.length);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const selected = results[selectedIndex];
        if (selected) {
          void handleSelect(selected);
        }
      }
    },
    [handleSelect, results, selectedIndex, selectedMemoryId, setSearchModalOpen],
  );

  const tabs: SearchCategoryTab[] = ['All', 'Memories', 'Chats'];

  const getCategoryIcon = (category: string) => {
    if (category === 'chats') {
      return (
        <MessageSquare
          className="w-4 h-4 text-[var(--text-muted)] shrink-0"
          strokeWidth={2}
          aria-hidden="true"
        />
      );
    }
    return (
      <BookOpen
        className="w-4 h-4 text-[var(--text-muted)] shrink-0"
        strokeWidth={2}
        aria-hidden="true"
      />
    );
  };

  return (
    <MotionDialog
      open={isSearchModalOpen}
      onOpenChange={setSearchModalOpen}
      title="Universal Search"
    >
      <div
        className="fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 z-50 w-[calc(100%-2rem)] max-w-[580px] max-h-[75vh] bg-[var(--bg-card)] border border-[var(--border-strong)] rounded-2xl p-4 flex flex-col text-[var(--text-primary)] overflow-hidden"
        onKeyDown={handleModalKeyDown}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Search Input Header */}
        <div className="flex items-center gap-3 pb-3 border-b border-[var(--border-hairline)]">
          {selectedMemoryId ? (
            <button
              type="button"
              onClick={() => setSelectedMemoryId(null)}
              aria-label="Back to search results"
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] cursor-pointer shrink-0"
            >
              <ArrowLeft className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          ) : (
            <Search
              className="w-4 h-4 text-[var(--text-muted)] shrink-0"
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              if (selectedMemoryId) setSelectedMemoryId(null);
            }}
            placeholder="Search saved memories and chats"
            aria-label="Search"
            className="flex-1 min-w-0 bg-transparent text-[var(--text-primary)] placeholder:text-[var(--text-muted)] text-sm outline-none font-normal focus-visible:outline-none selection:bg-[var(--accent-soft)] selection:text-[var(--text-primary)]"
          />
          {query ? (
            <button
              type="button"
              onClick={() => {
                setQuery('');
                setDebouncedQuery('');
                setSelectedMemoryId(null);
              }}
              aria-label="Clear search"
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] shrink-0"
            >
              <X className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          ) : (
            <kbd className="hidden sm:inline-block px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs text-[var(--text-muted)] font-sans tabular-nums shrink-0">
              Esc
            </kbd>
          )}
        </div>

        {/* Filter Tabs (hidden in detail view) */}
        {!selectedMemoryId && (
          <div className="flex items-center gap-2 py-3 border-b border-[var(--border-hairline)]">
            {tabs.map((tab) => {
              const isActive = activeTab === tab;
              return (
                <button
                  key={tab}
                  type="button"
                  onClick={() => setActiveTab(tab)}
                  className={cn(
                    'h-8 px-3 inline-flex items-center rounded-lg text-xs font-medium cursor-pointer',
                    'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                    isActive
                      ? 'bg-[var(--bg-raised)] text-[var(--text-primary)] border border-[var(--border-strong)]'
                      : 'text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)]/60 border border-transparent',
                  )}
                >
                  {tab}
                </button>
              );
            })}
          </div>
        )}

        {/* Results or Memory Detail Container */}
        <div className="flex-1 overflow-y-auto py-3 space-y-2 max-h-[calc(75vh-180px)]">
          {selectedMemoryId ? (
            memoryDetailQuery.isLoading ? (
              <div className="py-12 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
                <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
                <span>Loading memory detail...</span>
              </div>
            ) : memoryDetailQuery.isError ? (
              <div
                role="alert"
                className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-4 space-y-3 text-xs"
              >
                <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
                  <AlertCircle
                    className="w-4 h-4 shrink-0 mt-0.5"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <span>
                    {memoryDetailQuery.error instanceof Error
                      ? memoryDetailQuery.error.message
                      : 'Unable to load memory details.'}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => void memoryDetailQuery.refetch()}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
                >
                  <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                  <span>Retry</span>
                </button>
              </div>
            ) : memoryDetailQuery.data ? (
              <div className="space-y-3 px-1">
                <div className="flex items-start justify-between gap-3">
                  <h3 className="text-base font-medium text-[var(--text-primary)]">
                    {memoryDetailQuery.data.title}
                  </h3>
                  <button
                    type="button"
                    onClick={() => handleOpenInLibrary(memoryDetailQuery.data.item_id)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] cursor-pointer shrink-0"
                  >
                    <ExternalLink className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                    <span>Open in library</span>
                  </button>
                </div>

                {memoryDetailQuery.data.summary && (
                  <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                    {memoryDetailQuery.data.summary}
                  </p>
                )}

                {memoryDetailQuery.data.claims.length > 0 && (
                  <div className="space-y-1">
                    <p className="text-xs font-medium text-[var(--text-muted)]">Claims</p>
                    <ul className="list-disc pl-5 space-y-1 text-xs text-[var(--text-secondary)]">
                      {memoryDetailQuery.data.claims.map((claim, i) => (
                        <li key={i}>{claim}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {memoryDetailQuery.data.extracted_text && (
                  <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-page)] p-3 text-xs font-sans text-[var(--text-secondary)] whitespace-pre-wrap max-h-48 overflow-y-auto">
                    {memoryDetailQuery.data.extracted_text}
                  </div>
                )}
              </div>
            ) : null
          ) : !debouncedQuery ? (
            <div className="wm-empty-enter py-12 text-center text-[var(--text-muted)]">
              <Search
                className="w-4 h-4 mx-auto mb-2 text-[var(--text-muted)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <p className="text-sm font-medium text-[var(--text-secondary)]">
                Search your saved knowledge
              </p>
              <p className="text-xs text-[var(--text-muted)] mt-1">
                Type a keyword to search across saved memories and conversations.
              </p>
            </div>
          ) : searchQuery.isLoading ? (
            <div className="py-12 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
              <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
              <span>Searching...</span>
            </div>
          ) : searchQuery.isError ? (
            <div
              role="alert"
              className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-4 space-y-3 text-xs"
            >
              <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
                <AlertCircle
                  className="w-4 h-4 shrink-0 mt-0.5"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>
                  {searchQuery.error instanceof Error
                    ? searchQuery.error.message
                    : 'Search request failed.'}
                </span>
              </div>
              <button
                type="button"
                onClick={() => void searchQuery.refetch()}
                className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
              >
                <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                <span>Retry</span>
              </button>
            </div>
          ) : results.length === 0 ? (
            <div className="wm-empty-enter py-12 text-center text-[var(--text-muted)]">
              <Search
                className="w-4 h-4 mx-auto mb-2 text-[var(--text-muted)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <p className="text-sm font-medium text-[var(--text-secondary)]">
                No matching results
              </p>
              <p className="text-xs text-[var(--text-muted)] mt-1">
                No saved memories or conversations matched &ldquo;{debouncedQuery}&rdquo;.
              </p>
            </div>
          ) : (
            results.map((item, idx) => {
              const isSelected = idx === selectedIndex;
              const scoreText = formatScore(item.score);
              const isLoadingThis =
                loadingChatId !== null &&
                (loadingChatId === item.conversation_id || loadingChatId === item.id);

              return (
                <button
                  key={`${item.category}-${item.id}`}
                  type="button"
                  onClick={() => void handleSelect(item)}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  disabled={loadingChatId !== null}
                  className={cn(
                    'w-full text-left p-3 rounded-lg border border-l-2 cursor-pointer disabled:opacity-60',
                    'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                    isSelected
                      ? 'border-[var(--border-strong)] border-l-2 border-l-[var(--accent)] bg-[var(--bg-raised)]'
                      : 'bg-transparent border-transparent border-l-transparent hover:bg-[var(--bg-raised)]/60',
                  )}
                >
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-sm font-medium text-[var(--text-primary)] truncate">
                      {item.title}
                    </span>
                    <div className="flex items-center gap-3 shrink-0">
                      <span className="inline-flex items-center gap-1 text-xs font-sans tabular-nums text-[var(--text-muted)]">
                        {getCategoryIcon(item.category)}
                        <span className="capitalize">{item.category}</span>
                      </span>
                      {scoreText && (
                        <span className="text-xs font-sans font-medium tabular-nums text-[var(--accent-ring)]">
                          {scoreText}
                        </span>
                      )}
                    </div>
                  </div>

                  {item.snippet && (
                    <p className="text-xs text-[var(--text-secondary)] line-clamp-2 mt-1 leading-relaxed">
                      {item.snippet}
                    </p>
                  )}

                  <div className="flex items-center justify-between gap-2 mt-2 text-xs text-[var(--text-muted)]">
                    <span className="tabular-nums">{formatUpdatedAt(item.updated_at)}</span>
                    {isLoadingThis ? (
                      <Loader2
                        className="w-3.5 h-3.5 animate-spin"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                    ) : (
                      isSelected && (
                        <span className="inline-flex items-center gap-1 text-xs text-[var(--text-secondary)] font-sans tabular-nums">
                          <span>Open</span>
                          <CornerDownLeft
                            className="w-4 h-4 text-[var(--text-muted)]"
                            strokeWidth={2}
                            aria-hidden="true"
                          />
                        </span>
                      )
                    )}
                  </div>
                </button>
              );
            })
          )}
        </div>

        {/* Modal Footer */}
        <div className="pt-3 border-t border-[var(--border-hairline)] flex items-center justify-between gap-3 text-xs text-[var(--text-muted)]">
          <div className="flex items-center gap-3">
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-sans tabular-nums text-[var(--text-secondary)]">
                ↑↓
              </kbd>
              <span>navigate</span>
            </span>
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-sans tabular-nums text-[var(--text-secondary)]">
                ↵
              </kbd>
              <span>open</span>
            </span>
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-sans tabular-nums text-[var(--text-secondary)]">
                Esc
              </kbd>
              <span>close</span>
            </span>
          </div>
          <span className="font-sans tabular-nums shrink-0">{results.length} results</span>
        </div>
      </div>
    </MotionDialog>
  );
}

export default SearchModal;
