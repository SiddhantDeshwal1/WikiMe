'use client';

import React, { useEffect, useCallback } from 'react';
import { X, SquarePen, MessageSquare, Clock } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { cn } from '@/lib/utils';

export interface HistoryItem {
  id: string;
  title: string;
  timestamp: string;
  preview: string;
}

export const MOCK_HISTORY_CONVERSATIONS: HistoryItem[] = [
  {
    id: 'conv-arch-patterns',
    title: 'Architecture Patterns Deep Dive',
    timestamp: '2 hours ago',
    preview: 'CQRS and Event Sourcing with Saga pattern in distributed services.',
  },
  {
    id: 'conv-pg-qdrant',
    title: 'PostgreSQL vs Qdrant Vector Setup',
    timestamp: 'Yesterday',
    preview: 'Benchmarking pgvector HNSW indexing against native Qdrant collections.',
  },
  {
    id: 'conv-fastapi-sse',
    title: 'FastAPI Ingress Routing & SSE',
    timestamp: '3 days ago',
    preview: 'Reverse proxy streaming configuration with proxy_buffering disabled.',
  },
  {
    id: 'conv-nextjs-docker',
    title: 'Next.js 15 Standalone Docker Deployment',
    timestamp: '5 days ago',
    preview: 'Multi-stage Dockerfile bundling standalone server.js and assets.',
  },
  {
    id: 'conv-latex-engine',
    title: 'LaTeX Formula Rendering Engine',
    timestamp: 'Last week',
    preview: 'KaTeX and remark-math pipeline for CommonMark typography and matrices.',
  },
];

export function HistoryDrawer() {
  const isHistoryDrawerOpen = useUIStore((state) => state.isHistoryDrawerOpen);
  const setHistoryDrawerOpen = useUIStore((state) => state.setHistoryDrawerOpen);
  const resetChat = useChatStore((state) => state.resetChat);
  const setMessages = useChatStore((state) => state.setMessages);

  // Close on Escape
  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isHistoryDrawerOpen) {
        setHistoryDrawerOpen(false);
      }
    },
    [isHistoryDrawerOpen, setHistoryDrawerOpen],
  );

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  const handleNewChat = () => {
    resetChat();
    setHistoryDrawerOpen(false);
  };

  const handleSelectSession = (item: HistoryItem) => {
    setMessages([
      {
        id: `msg-${item.id}-usr`,
        role: 'user',
        content: `Open historical session: ${item.title}`,
        timestamp: new Date().toISOString(),
      },
      {
        id: `msg-${item.id}-ast`,
        role: 'assistant',
        content: `Loaded session **${item.title}** (${item.timestamp}).\n\n${item.preview}`,
        timestamp: new Date().toISOString(),
      },
    ]);
    setHistoryDrawerOpen(false);
  };

  return (
    <>
      {/* Backdrop */}
      <div
        className={cn(
          'fixed inset-0 bg-[var(--bg-rail)]/80 backdrop-blur-[2px] z-40 transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
          isHistoryDrawerOpen ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none',
        )}
        onClick={() => setHistoryDrawerOpen(false)}
        aria-hidden="true"
      />

      {/* Slide-over panel */}
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Conversations History"
        className={cn(
          'fixed top-0 left-0 bottom-0 w-[320px] h-screen z-50 bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col',
          'transition-transform duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
          isHistoryDrawerOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        {/* Header */}
        <div className="h-14 px-5 border-b border-[var(--border-hairline)] flex items-center justify-between shrink-0">
          <h2 className="text-base font-medium text-[var(--text-primary)]">Conversations</h2>
          <button
            type="button"
            onClick={() => setHistoryDrawerOpen(false)}
            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            aria-label="Close History Drawer"
          >
            <X className="w-4 h-4" strokeWidth={1.5} />
          </button>
        </div>

        {/* Action Button: New Chat */}
        <div className="p-4 border-b border-[var(--border-hairline)]">
          <button
            type="button"
            onClick={handleNewChat}
            className="w-full flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-[var(--accent-ink)] text-sm font-medium transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            <SquarePen className="w-4 h-4" strokeWidth={1.5} />
            <span>New chat</span>
          </button>
        </div>

        {/* List of Mock Conversations */}
        <div className="flex-1 overflow-y-auto px-3 py-3 space-y-1">
          <div className="px-3 pb-2 font-medium text-xs text-[var(--text-muted)]">Recent chats</div>
          {MOCK_HISTORY_CONVERSATIONS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => handleSelectSession(item)}
              className="w-full text-left rounded-xl p-3 hover:bg-[var(--bg-card)] border border-transparent hover:border-[var(--border-hairline)] transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <div className="flex items-start gap-3">
                <div className="p-1.5 rounded-lg bg-[var(--bg-card)] group-hover:bg-[var(--bg-raised)] text-[var(--text-muted)] group-hover:text-[var(--text-primary)] transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] shrink-0">
                  <MessageSquare className="w-4 h-4" strokeWidth={1.5} />
                </div>
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-medium text-[var(--text-primary)] truncate leading-snug">
                    {item.title}
                  </p>
                  <p className="text-xs text-[var(--text-secondary)] truncate mt-1 leading-snug">
                    {item.preview}
                  </p>
                  <div className="flex items-center gap-1.5 mt-2 text-xs text-[var(--text-muted)] tabular-nums">
                    <Clock className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                    <span>{item.timestamp}</span>
                  </div>
                </div>
              </div>
            </button>
          ))}
        </div>

        {/* Footer */}
        <div className="px-5 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between">
          <span className="font-mono tabular-nums">
            {MOCK_HISTORY_CONVERSATIONS.length} conversations
          </span>
          <span className="font-mono tabular-nums text-[var(--text-muted)]">WikiMe</span>
        </div>
      </aside>
    </>
  );
}

export default HistoryDrawer;
