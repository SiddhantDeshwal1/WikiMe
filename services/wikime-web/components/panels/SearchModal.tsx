'use client';

import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { Search, X, MessageSquare, BookOpen, StickyNote, CornerDownLeft } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { cn } from '@/lib/utils';
import { toast } from 'sonner';

export type SearchCategory = 'All' | 'Memories' | 'Notes' | 'Chats';

export interface SearchResultItem {
  id: string;
  category: 'Memories' | 'Notes' | 'Chats';
  title: string;
  snippet: string;
  similarity: number;
  date: string;
}

export const MOCK_SEARCH_RESULTS: SearchResultItem[] = [
  {
    id: 'res-1',
    category: 'Memories',
    title: 'Distributed Consensus in Multi-Raft Clusters',
    snippet:
      'Evaluation of leader election lease times and heartbeat timeouts under network partition scenarios.',
    similarity: 96,
    date: '2 hours ago',
  },
  {
    id: 'res-2',
    category: 'Chats',
    title: 'PostgreSQL vs Qdrant Vector Setup',
    snippet:
      'Benchmarking pgvector HNSW indexing against native Qdrant collections with payload filtering.',
    similarity: 92,
    date: 'Yesterday',
  },
  {
    id: 'res-3',
    category: 'Notes',
    title: 'FastAPI Ingress Routing & SSE Buffering',
    snippet:
      'Must set proxy_buffering off and X-Accel-Buffering no in Nginx reverse proxy configurations.',
    similarity: 89,
    date: '3 days ago',
  },
  {
    id: 'res-4',
    category: 'Memories',
    title: 'Next.js 15 Standalone Docker Architecture',
    snippet:
      'Multi-stage Dockerfile bundling standalone server.js and public assets copying for low image size.',
    similarity: 85,
    date: '5 days ago',
  },
  {
    id: 'res-5',
    category: 'Notes',
    title: 'KaTeX Math Rendering Pipeline',
    snippet:
      'Integrate remark-math with rehype-katex and import katex/dist/katex.min.css for mathematical typography.',
    similarity: 82,
    date: 'Last week',
  },
  {
    id: 'res-6',
    category: 'Chats',
    title: 'LaTeX Formula Rendering Engine',
    snippet:
      'Discussion on inline versus block latex expressions and rendering matrix brackets in assistant responses.',
    similarity: 78,
    date: '2 weeks ago',
  },
];

export function SearchModal() {
  const isSearchModalOpen = useUIStore((state) => state.isSearchModalOpen);
  const setSearchModalOpen = useUIStore((state) => state.setSearchModalOpen);
  const toggleSearchModal = useUIStore((state) => state.toggleSearchModal);
  const setMessages = useChatStore((state) => state.setMessages);

  const [query, setQuery] = useState('');
  const [activeTab, setActiveTab] = useState<SearchCategory>('All');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const resultsContainerRef = useRef<HTMLDivElement>(null);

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

  // Focus input whenever opened
  useEffect(() => {
    if (isSearchModalOpen) {
      setQuery('');
      setSelectedIndex(0);
      const timer = setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
      return () => clearTimeout(timer);
    }
  }, [isSearchModalOpen]);

  // Live filtered results
  const filteredResults = useMemo(() => {
    return MOCK_SEARCH_RESULTS.filter((item) => {
      const matchesCategory = activeTab === 'All' || item.category === activeTab;
      const q = query.trim().toLowerCase();
      const matchesQuery =
        !q || item.title.toLowerCase().includes(q) || item.snippet.toLowerCase().includes(q);
      return matchesCategory && matchesQuery;
    });
  }, [activeTab, query]);

  // Reset selected index when filters change
  useEffect(() => {
    setSelectedIndex(0);
  }, [activeTab, query]);

  // Handle Selection
  const handleSelect = useCallback(
    (item: SearchResultItem) => {
      setSearchModalOpen(false);
      toast.success(`Loaded "${item.title}"`, {
        description: `${item.category} • ${item.similarity}% match`,
      });

      if (item.category === 'Chats') {
        setMessages([
          {
            id: `msg-${item.id}-usr`,
            role: 'user',
            content: `Recall chat: ${item.title}`,
            timestamp: new Date().toISOString(),
          },
          {
            id: `msg-${item.id}-ast`,
            role: 'assistant',
            content: `Retrieved historical chat: **${item.title}**\n\n${item.snippet}`,
            timestamp: new Date().toISOString(),
          },
        ]);
      }
    },
    [setSearchModalOpen, setMessages],
  );

  // Keyboard navigation inside modal
  const handleModalKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setSearchModalOpen(false);
        return;
      }

      if (filteredResults.length === 0) return;

      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIndex((prev) => (prev + 1) % filteredResults.length);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIndex((prev) => (prev - 1 + filteredResults.length) % filteredResults.length);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const selected = filteredResults[selectedIndex];
        if (selected) {
          handleSelect(selected);
        }
      }
    },
    [filteredResults, selectedIndex, handleSelect, setSearchModalOpen],
  );

  if (!isSearchModalOpen) return null;

  const tabs: SearchCategory[] = ['All', 'Memories', 'Notes', 'Chats'];

  const getCategoryIcon = (category: SearchResultItem['category']) => {
    switch (category) {
      case 'Memories':
        return (
          <BookOpen
            className="w-4 h-4 text-[var(--text-muted)] shrink-0"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
      case 'Notes':
        return (
          <StickyNote
            className="w-4 h-4 text-[var(--text-muted)] shrink-0"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
      case 'Chats':
        return (
          <MessageSquare
            className="w-4 h-4 text-[var(--text-muted)] shrink-0"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-[2px] transition-[opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
      onClick={() => setSearchModalOpen(false)}
      onKeyDown={handleModalKeyDown}
      role="dialog"
      aria-modal="true"
      aria-label="Universal Search"
    >
      <div
        className="relative w-full max-w-[580px] max-h-[70vh] bg-[var(--bg-card)] border border-[var(--border-strong)] rounded-2xl p-4 flex flex-col text-[var(--text-primary)] overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Search Input Header */}
        <div className="flex items-center gap-3 pb-3 border-b border-[var(--border-hairline)]">
          <Search
            className="w-4 h-4 text-[var(--text-muted)] shrink-0"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search"
            aria-label="Search"
            className="flex-1 min-w-0 bg-transparent text-[var(--text-primary)] placeholder:text-[var(--text-muted)] text-sm outline-none font-normal focus-visible:outline-none selection:bg-[var(--accent-soft)] selection:text-[var(--text-primary)]"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label="Clear search"
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] shrink-0"
            >
              <X className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </button>
          ) : (
            <kbd className="hidden sm:inline-block px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs text-[var(--text-muted)] font-mono shrink-0">
              Esc
            </kbd>
          )}
        </div>

        {/* Filter Tabs */}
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

        {/* Results Container */}
        <div
          ref={resultsContainerRef}
          className="flex-1 overflow-y-auto py-3 space-y-2 max-h-[calc(70vh-180px)]"
        >
          {filteredResults.length === 0 ? (
            <div className="py-12 text-center text-[var(--text-muted)]">
              <Search
                className="w-4 h-4 mx-auto mb-2 text-[var(--text-muted)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <p className="text-sm font-medium text-[var(--text-secondary)]">
                No matching results
              </p>
              <p className="text-xs text-[var(--text-muted)] mt-1">
                Try keywords like &ldquo;vector&rdquo;, &ldquo;docker&rdquo;, or
                &ldquo;fastapi&rdquo;
              </p>
            </div>
          ) : (
            filteredResults.map((item, idx) => {
              const isSelected = idx === selectedIndex;
              return (
                <div
                  key={item.id}
                  onClick={() => handleSelect(item)}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={cn(
                    'p-3 rounded-lg border border-l-2 cursor-pointer',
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
                      <span className="inline-flex items-center gap-1 text-xs font-mono text-[var(--text-muted)]">
                        {getCategoryIcon(item.category)}
                        <span>{item.category}</span>
                      </span>
                      <span
                        className={cn(
                          'text-xs font-mono font-medium tabular-nums',
                          item.similarity >= 90
                            ? 'text-[var(--semantic-positive)]'
                            : 'text-[var(--accent-ring)]',
                        )}
                      >
                        {item.similarity}%
                      </span>
                    </div>
                  </div>

                  <p className="text-xs text-[var(--text-secondary)] line-clamp-2 mt-1 leading-relaxed">
                    {item.snippet}
                  </p>

                  <div className="flex items-center justify-between gap-2 mt-2 text-xs text-[var(--text-muted)]">
                    <span className="tabular-nums">{item.date}</span>
                    {isSelected && (
                      <span className="inline-flex items-center gap-1 text-xs text-[var(--text-secondary)] font-mono">
                        <span>Select</span>
                        <CornerDownLeft
                          className="w-4 h-4 text-[var(--text-muted)]"
                          strokeWidth={1.5}
                          aria-hidden="true"
                        />
                      </span>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Modal Footer */}
        <div className="pt-3 border-t border-[var(--border-hairline)] flex items-center justify-between gap-3 text-xs text-[var(--text-muted)]">
          <div className="flex items-center gap-3">
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-mono text-[var(--text-secondary)]">
                ↑↓
              </kbd>
              <span>navigate</span>
            </span>
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-mono text-[var(--text-secondary)]">
                ↵
              </kbd>
              <span>select</span>
            </span>
            <span className="flex items-center gap-2">
              <kbd className="px-2 py-1 leading-none rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-mono text-[var(--text-secondary)]">
                Esc
              </kbd>
              <span>close</span>
            </span>
          </div>
          <span className="font-mono tabular-nums shrink-0">{filteredResults.length} results</span>
        </div>
      </div>
    </div>
  );
}

export default SearchModal;
