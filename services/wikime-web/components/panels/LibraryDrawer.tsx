'use client';

import React, { useEffect, useCallback, useState, useMemo } from 'react';
import { X, Globe, FileText, Code2, Clock, Tag, ExternalLink, ArrowRight } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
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
    snippet: 'Always disable proxy_buffering and set keepalive_timeout to 65s for active SSE streams.',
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
    [isLibraryDrawerOpen, setLibraryDrawerOpen]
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
        return <Globe className="w-3.5 h-3.5 text-[#63A8F8]" />;
      case 'Manual Notes':
        return <FileText className="w-3.5 h-3.5 text-[#E5A93C]" />;
      case 'Code Snippets':
        return <Code2 className="w-3.5 h-3.5 text-[#48A04C]" />;
    }
  };

  const categories: KnowledgeCategory[] = [
    'All',
    'Web Articles',
    'Manual Notes',
    'Code Snippets',
  ];

  return (
    <>
      {/* Backdrop */}
      <div
        className={`fixed inset-0 bg-black/60 backdrop-blur-[2px] z-40 transition-opacity duration-300 ${
          isLibraryDrawerOpen ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none'
        }`}
        onClick={() => setLibraryDrawerOpen(false)}
        aria-hidden="true"
      />

      {/* Slide-over Panel from Left */}
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Knowledge Library"
        className={`fixed top-0 left-0 bottom-0 w-[360px] h-screen z-50 bg-[#0D0D0D] border-r border-[#1E1E1E] flex flex-col shadow-2xl transition-transform duration-300 ease-in-out ${
          isLibraryDrawerOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-[#1E1E1E]">
          <div className="flex items-center gap-2.5">
            <h2 className="text-[18px] font-medium text-[#EDEDED] tracking-tight">
              Knowledge Library
            </h2>
            <span className="px-2 py-0.5 rounded-full bg-[#1B1B1B] border border-[#2B2B2B] text-[11px] text-[#8E8E8E] font-medium">
              6 items
            </span>
          </div>
          <button
            type="button"
            onClick={() => setLibraryDrawerOpen(false)}
            className="p-1.5 rounded-lg text-[#8E8E8E] hover:text-[#EDEDED] hover:bg-[#1E1E1E] transition-colors cursor-pointer"
            aria-label="Close Knowledge Library"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Category Filter Pills */}
        <div className="flex items-center gap-1.5 px-4 py-3 border-b border-[#1A1A1A] overflow-x-auto scrollbar-none">
          {categories.map((cat) => {
            const isActive = activeCategory === cat;
            return (
              <button
                key={cat}
                type="button"
                onClick={() => setActiveCategory(cat)}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium whitespace-nowrap transition-all cursor-pointer ${
                  isActive
                    ? 'bg-[#1F1F1F] text-[#EDEDED] border border-[#333333]'
                    : 'text-[#888888] hover:text-[#D1D1D1] hover:bg-[#141414] border border-transparent'
                }`}
              >
                {cat}
              </button>
            );
          })}
        </div>

        {/* Cards Scroll Area */}
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3 scrollbar-thin scrollbar-thumb-[#252525]">
          {filteredCards.map((card) => (
            <div
              key={card.id}
              onClick={() => handleCardClick(card)}
              className="p-3.5 rounded-xl bg-[#121212] hover:bg-[#181818] border border-[#202020] hover:border-[#333333] transition-all duration-150 group cursor-pointer shadow-sm"
            >
              {/* Category & Domain */}
              <div className="flex items-center justify-between text-[11px] text-[#7A7A7A] mb-1.5">
                <div className="flex items-center gap-1.5">
                  {getCategoryIcon(card.category)}
                  <span className="font-medium text-[#A6A6A6]">{card.category}</span>
                </div>
                <div className="flex items-center gap-1 text-[#666666] group-hover:text-[#8E8E8E] transition-colors">
                  <span className="truncate max-w-[120px]">{card.domain}</span>
                  <ExternalLink className="w-2.5 h-2.5" />
                </div>
              </div>

              {/* Title */}
              <h3 className="text-[13px] font-medium text-[#EDEDED] group-hover:text-white leading-snug line-clamp-2">
                {card.title}
              </h3>

              {/* Snippet */}
              <p className="text-[12px] text-[#7E7E7E] line-clamp-2 mt-1.5 leading-relaxed">
                {card.snippet}
              </p>

              {/* Tags */}
              <div className="flex flex-wrap items-center gap-1.5 mt-2.5">
                {card.tags.map((tag) => (
                  <span
                    key={tag}
                    className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#1A1A1A] text-[#9E9E9E] border border-[#272727]"
                  >
                    <Tag className="w-2.5 h-2.5 opacity-60" />
                    {tag}
                  </span>
                ))}
              </div>

              {/* Footer */}
              <div className="flex items-center justify-between mt-3 pt-2 border-t border-[#1C1C1C] text-[11px] text-[#555555]">
                <div className="flex items-center gap-1">
                  <Clock className="w-3 h-3" />
                  <span>{card.savedDate}</span>
                </div>
                <span className="inline-flex items-center gap-1 text-[11px] text-[#63A8F8] opacity-0 group-hover:opacity-100 transition-opacity">
                  Preview <ArrowRight className="w-3 h-3" />
                </span>
              </div>
            </div>
          ))}
        </div>

        {/* Footer */}
        <div className="px-5 py-3 border-t border-[#1E1E1E] bg-[#0A0A0A] text-[11px] text-[#666666] flex items-center justify-between">
          <span>Synced across workspaces</span>
          <span className="font-mono text-[#444444]">WikiMe E-Brain</span>
        </div>
      </aside>
    </>
  );
}

export default LibraryDrawer;
