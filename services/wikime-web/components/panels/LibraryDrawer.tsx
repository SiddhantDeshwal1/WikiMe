'use client';

import React, { useEffect, useCallback, useState, useMemo } from 'react';
import { X, Globe, FileText, Code2, Clock, ExternalLink, ArrowRight } from 'lucide-react';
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
        return <Globe className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />;
      case 'Manual Notes':
        return <FileText className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />;
      case 'Code Snippets':
        return <Code2 className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />;
    }
  };

  const categories: KnowledgeCategory[] = ['All', 'Web Articles', 'Manual Notes', 'Code Snippets'];

  return (
    <>
      {/* Backdrop */}
      <div
        className={cn(
          'fixed inset-0 bg-[var(--bg-rail)]/80 backdrop-blur-[2px] z-40 transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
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
          'transition-transform duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
          isLibraryDrawerOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        {/* Header */}
        <div className="h-14 px-5 border-b border-[var(--border-hairline)] flex items-center justify-between shrink-0">
          <div className="flex items-center gap-3">
            <h2 className="text-base font-medium text-[var(--text-primary)]">Knowledge library</h2>
            <span className="font-mono text-xs text-[var(--text-muted)] tabular-nums">
              {MOCK_KNOWLEDGE_CARDS.length} items
            </span>
          </div>
          <button
            type="button"
            onClick={() => setLibraryDrawerOpen(false)}
            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            aria-label="Close Knowledge Library"
          >
            <X className="w-4 h-4" strokeWidth={1.5} />
          </button>
        </div>

        {/* Category Filter Tabs */}
        <div className="flex items-center gap-1 px-4 py-3 border-b border-[var(--border-hairline)] overflow-x-auto">
          {categories.map((cat) => {
            const isActive = activeCategory === cat;
            return (
              <button
                key={cat}
                type="button"
                onClick={() => setActiveCategory(cat)}
                className={cn(
                  'px-2.5 py-1 rounded-lg text-xs font-medium whitespace-nowrap cursor-pointer',
                  'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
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
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
          {filteredCards.map((card) => (
            <button
              key={card.id}
              type="button"
              onClick={() => handleCardClick(card)}
              className="w-full text-left rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-raised)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] p-4 transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              {/* Category & Domain */}
              <div className="flex items-center justify-between text-xs text-[var(--text-muted)] mb-2">
                <div className="flex items-center gap-2">
                  {getCategoryIcon(card.category)}
                  <span className="font-medium text-[var(--text-secondary)]">{card.category}</span>
                </div>
                <div className="flex items-center gap-1.5 text-[var(--text-muted)] group-hover:text-[var(--text-secondary)] transition-colors duration-150">
                  <span className="truncate max-w-[120px] font-mono text-xs">{card.domain}</span>
                  <ExternalLink className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                </div>
              </div>

              {/* Title */}
              <h3 className="text-sm font-medium text-[var(--text-primary)] leading-snug line-clamp-2">
                {card.title}
              </h3>

              {/* Snippet */}
              <p className="text-xs text-[var(--text-secondary)] line-clamp-2 mt-2 leading-relaxed">
                {card.snippet}
              </p>

              {/* Tags */}
              <div className="flex flex-wrap items-center gap-2 mt-3">
                {card.tags.map((tag) => (
                  <span
                    key={tag}
                    className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-mono bg-[var(--bg-raised)] text-[var(--text-secondary)] border border-[var(--border-hairline)]"
                  >
                    {tag}
                  </span>
                ))}
              </div>

              {/* Footer */}
              <div className="flex items-center justify-between mt-3 pt-3 border-t border-[var(--border-hairline)] text-xs text-[var(--text-muted)]">
                <div className="flex items-center gap-2 tabular-nums">
                  <Clock className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                  <span>{card.savedDate}</span>
                </div>
                <span className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent-ring)] opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]">
                  <span>Preview</span>
                  <ArrowRight className="w-4 h-4 text-current" strokeWidth={1.5} />
                </span>
              </div>
            </button>
          ))}
        </div>

        {/* Footer */}
        <div className="px-5 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between">
          <span>Synced across workspaces</span>
          <span className="font-mono text-[var(--text-muted)]">WikiMe</span>
        </div>
      </aside>
    </>
  );
}

export default LibraryDrawer;
