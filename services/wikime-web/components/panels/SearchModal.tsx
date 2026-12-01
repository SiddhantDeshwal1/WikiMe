'use client';

import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import {
  Search,
  X,
  MessageSquare,
  BookOpen,
  StickyNote,
  CornerDownLeft,
  Sparkles,
} from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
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
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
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
      setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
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

  const getCategoryBadge = (category: SearchResultItem['category']) => {
    switch (category) {
      case 'Memories':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#102A45] text-[#63A8F8] border border-[#1C436E]">
            <BookOpen className="w-3 h-3" />
            Memories
          </span>
        );
      case 'Notes':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#2E220F] text-[#E5A93C] border border-[#523C1A]">
            <StickyNote className="w-3 h-3" />
            Notes
          </span>
        );
      case 'Chats':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#122A16] text-[#48A04C] border border-[#1E4A25]">
            <MessageSquare className="w-3 h-3" />
            Chats
          </span>
        );
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/75 backdrop-blur-sm transition-opacity"
      onClick={() => setSearchModalOpen(false)}
      onKeyDown={handleModalKeyDown}
      role="dialog"
      aria-modal="true"
      aria-label="Universal Search"
    >
      <div
        className="relative w-full max-w-[580px] max-h-[70vh] bg-[#0E0E0E] border border-[#222222] rounded-[16px] p-5 shadow-2xl flex flex-col text-[#EDEDED] overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Search Input Header */}
        <div className="flex items-center gap-3 pb-4 border-b border-[#1F1F1F]">
          <Search className="w-5 h-5 text-[#888888] shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search saved memories, notes, and chats..."
            className="flex-1 bg-transparent text-[#EDEDED] placeholder-[#666666] text-[15px] outline-none font-normal"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery('')}
              className="text-[#666666] hover:text-[#EDEDED] p-1 rounded-md transition-colors cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          ) : (
            <span className="hidden sm:inline-block px-1.5 py-0.5 rounded bg-[#1B1B1B] border border-[#2B2B2B] text-[10px] text-[#777777] font-mono">
              ESC
            </span>
          )}
        </div>

        {/* Filter Tabs */}
        <div className="flex items-center gap-1.5 py-3 border-b border-[#1A1A1A]">
          {tabs.map((tab) => {
            const isActive = activeTab === tab;
            return (
              <button
                key={tab}
                type="button"
                onClick={() => setActiveTab(tab)}
                className={`px-3 py-1 rounded-lg text-xs font-medium transition-all cursor-pointer ${
                  isActive
                    ? 'bg-[#1F1F1F] text-[#EDEDED] border border-[#333333]'
                    : 'text-[#888888] hover:text-[#D1D1D1] hover:bg-[#141414] border border-transparent'
                }`}
              >
                {tab}
              </button>
            );
          })}
        </div>

        {/* Results Container */}
        <div
          ref={resultsContainerRef}
          className="flex-1 overflow-y-auto py-3 space-y-1.5 scrollbar-thin scrollbar-thumb-[#252525] max-h-[calc(70vh-170px)]"
        >
          {filteredResults.length === 0 ? (
            <div className="py-12 text-center text-[#666666]">
              <Search className="w-8 h-8 mx-auto mb-2 text-[#444444]" />
              <p className="text-sm">No matching memories or chats found</p>
              <p className="text-xs text-[#555555] mt-1">
                Try searching for keywords like &ldquo;vector&rdquo;, &ldquo;docker&rdquo;, or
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
                  className={`p-3 rounded-xl border transition-all cursor-pointer ${
                    isSelected
                      ? 'bg-[#1B1B1B] border-[#383838] shadow-sm'
                      : 'bg-transparent border-transparent hover:bg-[#141414]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[14px] font-medium text-[#EDEDED] truncate">
                      {item.title}
                    </span>
                    <div className="flex items-center gap-2 shrink-0">
                      {getCategoryBadge(item.category)}
                      <span className="inline-flex items-center gap-0.5 text-[11px] font-mono font-medium text-[#48A04C] bg-[#102213] px-1.5 py-0.5 rounded border border-[#193B1F]">
                        <Sparkles className="w-2.5 h-2.5" />
                        {item.similarity}%
                      </span>
                    </div>
                  </div>

                  <p className="text-[12px] text-[#888888] line-clamp-2 mt-1.5 leading-relaxed">
                    {item.snippet}
                  </p>

                  <div className="flex items-center justify-between mt-2 pt-1 text-[11px] text-[#555555]">
                    <span>{item.date}</span>
                    {isSelected && (
                      <span className="flex items-center gap-1 text-[10px] text-[#8E8E8E] font-mono">
                        Select <CornerDownLeft className="w-3 h-3" />
                      </span>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Modal Footer */}
        <div className="pt-3 border-t border-[#1C1C1C] flex items-center justify-between text-[11px] text-[#666666]">
          <div className="flex items-center gap-3">
            <span className="flex items-center gap-1">
              <kbd className="px-1.5 py-0.5 rounded bg-[#181818] border border-[#262626] text-[10px] font-mono text-[#888]">
                ↑↓
              </kbd>{' '}
              navigate
            </span>
            <span className="flex items-center gap-1">
              <kbd className="px-1.5 py-0.5 rounded bg-[#181818] border border-[#262626] text-[10px] font-mono text-[#888]">
                ↵
              </kbd>{' '}
              select
            </span>
            <span className="flex items-center gap-1">
              <kbd className="px-1.5 py-0.5 rounded bg-[#181818] border border-[#262626] text-[10px] font-mono text-[#888]">
                esc
              </kbd>{' '}
              close
            </span>
          </div>
          <span>{filteredResults.length} results</span>
        </div>
      </div>
    </div>
  );
}

export default SearchModal;
