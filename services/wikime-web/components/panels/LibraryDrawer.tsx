'use client';

import React, { useEffect, useCallback, useState, useMemo } from 'react';
import { X, Globe, FileText, Code2, Clock, ExternalLink } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';
import { toast } from 'sonner';

export type KnowledgeCategory = 'All' | 'Web Articles' | 'Manual Notes' | 'Code Snippets';

export interface KnowledgeItem {
  id: string;
  category: 'Web Articles' | 'Manual Notes' | 'Code Snippets';
  title: string;
  domain: string;
  savedDate: string;
  tags: string[];
  snippet: string;
}

export const MOCK_KNOWLEDGE_CARDS: KnowledgeItem[] = [
  {
    id: 'k-1',
    category: 'Web Articles',
    title: 'Scaling Distributed Tracing with OpenTelemetry and Jaeger',
    domain: 'engineering.uber.com',
    savedDate: '3 hours ago',
    tags: ['Tracing', 'Distributed Systems', 'OTel'],
    snippet: 'Architecture patterns for sampling high-volume spans across 4000+ microservices.',
  },
  {
    id: 'k-2',
    category: 'Web Articles',
    title: 'HNSW Vector Indexes in High-Dimensional Qdrant Clusters',
    domain: 'qdrant.tech',
    savedDate: 'Yesterday',
    tags: ['Vectors', 'Embeddings', 'HNSW'],
    snippet: 'Tuning distance metrics and quantization for sub-10ms similarity searches.',
  },
  {
    id: 'k-3',
    category: 'Manual Notes',
    title: 'Production Checklist for SSE Endpoints behind Nginx',
    domain: 'notes.internal',
    savedDate: '2 days ago',
    tags: ['SSE', 'Nginx', 'FastAPI'],
    snippet:
      'Always disable proxy_buffering and set keepalive_timeout to 65s for active SSE streams.',
  },
  {
    id: 'k-4',
    category: 'Manual Notes',
    title: 'Authentication Token Invalidation & Refresh Logic',
    domain: 'notes.internal',
    savedDate: '4 days ago',
    tags: ['Auth', 'JWT', 'Security'],
    snippet: 'Short-lived access tokens in memory combined with HttpOnly secure refresh cookies.',
  },
  {
    id: 'k-5',
    category: 'Code Snippets',
    title: 'Resilient SSE EventSource Wrapper with Bearer Auth',
    domain: 'gist.github.com',
    savedDate: 'Last week',
    tags: ['TypeScript', 'SSE', 'React'],
    snippet: 'fetch-event-source implementation with exponential backoff and error recovery.',
  },
  {
    id: 'k-6',
    category: 'Code Snippets',
    title: 'Next.js Standalone Docker Multi-Stage Optimization',
    domain: 'github.com/wikime',
    savedDate: '2 weeks ago',
    tags: ['Docker', 'Next.js', 'DevOps'],
    snippet: 'Dockerfile copying only .next/standalone and node_modules to achieve < 150MB images.',
  },
];

export function LibraryDrawer() {
  const isLibraryDrawerOpen = useUIStore((state) => state.isLibraryDrawerOpen);
  const setLibraryDrawerOpen = useUIStore((state) => state.setLibraryDrawerOpen);

  const [activeCategory, setActiveCategory] = useState<KnowledgeCategory>('All');

  // Close on Escape
  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isLibraryDrawerOpen) {
        setLibraryDrawerOpen(false);
      }
    },
    [isLibraryDrawerOpen, setLibraryDrawerOpen],
  );

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  const filteredCards = useMemo(() => {
    if (activeCategory === 'All') return MOCK_KNOWLEDGE_CARDS;
    return MOCK_KNOWLEDGE_CARDS.filter((card) => card.category === activeCategory);
  }, [activeCategory]);

  const handleCardClick = (card: KnowledgeItem) => {
    toast.info(`Preview: ${card.title}`, {
      description: `${card.category} • ${card.domain} • Saved ${card.savedDate}`,
    });
  };

  const getCategoryIcon = (category: KnowledgeItem['category']) => {
    switch (category) {
      case 'Web Articles':
        return (
          <Globe
            className="w-4 h-4 text-[var(--text-muted)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
      case 'Manual Notes':
        return (
          <FileText
            className="w-4 h-4 text-[var(--text-muted)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
      case 'Code Snippets':
        return (
          <Code2
            className="w-4 h-4 text-[var(--text-muted)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        );
    }
  };

  const categories: KnowledgeCategory[] = ['All', 'Web Articles', 'Manual Notes', 'Code Snippets'];

  return (
    <>
      {/* Backdrop */}
      <div
        className={cn(
          'fixed inset-0 bg-black/60 backdrop-blur-[2px] z-40 transition-[opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          isLibraryDrawerOpen ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none',
        )}
        onClick={() => setLibraryDrawerOpen(false)}
        aria-hidden="true"
      />

      {/* Slide-over Panel from Left */}
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Knowledge Library"
        className={cn(
          'fixed top-0 left-0 bottom-0 w-[360px] h-screen z-50 bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col',
          'transition-[transform] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          isLibraryDrawerOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        {/* Header */}
        <div className="h-14 px-4 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <h2 className="text-base font-medium text-[var(--text-primary)] truncate">
              Knowledge library
            </h2>
            <span className="font-mono text-xs text-[var(--text-muted)] tabular-nums shrink-0">
              {MOCK_KNOWLEDGE_CARDS.length} items
            </span>
          </div>
          <button
            type="button"
            onClick={() => setLibraryDrawerOpen(false)}
            className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] shrink-0"
            aria-label="Close Knowledge Library"
          >
            <X className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>

        {/* Category Filter Tabs */}
        <div className="flex items-center gap-2 px-4 py-3 border-b border-[var(--border-hairline)] overflow-x-auto shrink-0">
          {categories.map((cat) => {
            const isActive = activeCategory === cat;
            return (
              <button
                key={cat}
                type="button"
                onClick={() => setActiveCategory(cat)}
                className={cn(
                  'h-8 px-3 inline-flex items-center rounded-lg text-xs font-medium whitespace-nowrap cursor-pointer shrink-0',
                  'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                  isActive
                    ? 'bg-[var(--bg-raised)] text-[var(--text-primary)] border border-[var(--border-strong)]'
                    : 'text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-card)] border border-transparent',
                )}
              >
                {cat}
              </button>
            );
          })}
        </div>

        {/* Cards Scroll Area */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {filteredCards.map((card) => (
            <button
              key={card.id}
              type="button"
              onClick={() => handleCardClick(card)}
              className="w-full text-left rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-raised)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] p-4 transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              {/* Category */}
              <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)] mb-2">
                {getCategoryIcon(card.category)}
                <span className="font-medium">{card.category}</span>
              </div>

              {/* Title */}
              <h3 className="text-sm font-medium text-[var(--text-primary)] leading-snug line-clamp-2">
                {card.title}
              </h3>

              {/* Snippet */}
              <p className="text-xs text-[var(--text-secondary)] line-clamp-2 mt-2 leading-relaxed">
                {card.snippet}
              </p>

              {/* Inline Mono Metadata Tags */}
              <p className="mt-3 text-xs font-mono text-[var(--text-muted)] truncate">
                {card.tags.join(' · ')}
              </p>

              {/* Footer: Domain + Date */}
              <div className="flex items-center justify-between gap-2 mt-3 pt-3 border-t border-[var(--border-hairline)] text-xs text-[var(--text-muted)]">
                <div className="flex items-center gap-2 min-w-0 font-mono group-hover:text-[var(--text-secondary)] transition-[color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none">
                  <ExternalLink
                    className="w-4 h-4 shrink-0 text-[var(--text-muted)]"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  />
                  <span className="truncate">{card.domain}</span>
                </div>
                <div className="flex items-center gap-2 shrink-0 tabular-nums">
                  <Clock
                    className="w-4 h-4 text-[var(--text-muted)]"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  />
                  <span>{card.savedDate}</span>
                </div>
              </div>
            </button>
          ))}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between gap-2">
          <span>Synced across workspaces</span>
          <span className="font-mono text-[var(--text-muted)]">WikiMe</span>
        </div>
      </aside>
    </>
  );
}

export default LibraryDrawer;
