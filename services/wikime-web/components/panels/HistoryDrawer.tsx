'use client';

import React, { useEffect, useCallback } from 'react';
import { X, SquarePen, MessageSquare, Clock } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';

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
        className={`fixed inset-0 bg-black/60 backdrop-blur-[2px] z-40 transition-opacity duration-300 ${
          isHistoryDrawerOpen ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none'
        }`}
        onClick={() => setHistoryDrawerOpen(false)}
        aria-hidden="true"
      />

      {/* Slide-over panel */}
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Conversations History"
        className={`fixed top-0 left-0 bottom-0 w-[320px] h-screen z-50 bg-[#0D0D0D] border-r border-[#1E1E1E] flex flex-col shadow-2xl transition-transform duration-300 ease-in-out ${
          isHistoryDrawerOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-[#1E1E1E]">
          <h2 className="text-[18px] font-medium text-[#EDEDED] tracking-tight">
            Conversations History
          </h2>
          <button
            type="button"
            onClick={() => setHistoryDrawerOpen(false)}
            className="p-1.5 rounded-lg text-[#8E8E8E] hover:text-[#EDEDED] hover:bg-[#1E1E1E] transition-colors cursor-pointer"
            aria-label="Close History Drawer"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Action Button: New Chat */}
        <div className="p-4 border-b border-[#1A1A1A]">
          <button
            type="button"
            onClick={handleNewChat}
            className="w-full flex items-center justify-center gap-2.5 px-4 py-2.5 rounded-xl bg-[#1B1B1B] hover:bg-[#252525] border border-[#292929] hover:border-[#383838] text-[#EDEDED] text-sm font-medium transition-all shadow-sm cursor-pointer"
          >
            <SquarePen className="w-4 h-4 text-[#EDEDED]" />
            <span>New Chat</span>
          </button>
        </div>

        {/* List of Mock Conversations */}
        <div className="flex-1 overflow-y-auto px-3 py-3 space-y-1.5 scrollbar-thin scrollbar-thumb-[#252525]">
          <div className="px-2 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-[#666666]">
            Recent Chats
          </div>
          {MOCK_HISTORY_CONVERSATIONS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => handleSelectSession(item)}
              className="w-full text-left p-3 rounded-xl transition-all duration-150 group border border-transparent hover:border-[#262626] hover:bg-[#1A1A1A] cursor-pointer"
            >
              <div className="flex items-start gap-2.5">
                <div className="p-1.5 rounded-lg bg-[#141414] group-hover:bg-[#222222] text-[#8E8E8E] group-hover:text-[#EDEDED] transition-colors shrink-0 mt-0.5">
                  <MessageSquare className="w-3.5 h-3.5" />
                </div>
                <div className="flex-1 min-w-0">
                  <p className="text-[13px] font-medium text-[#EDEDED] truncate leading-tight group-hover:text-white">
                    {item.title}
                  </p>
                  <p className="text-[12px] text-[#7A7A7A] truncate mt-1 leading-snug">
                    {item.preview}
                  </p>
                  <div className="flex items-center gap-1.5 mt-2 text-[11px] text-[#555555]">
                    <Clock className="w-3 h-3" />
                    <span>{item.timestamp}</span>
                  </div>
                </div>
              </div>
            </button>
          ))}
        </div>

        {/* Bottom subtle bar */}
        <div className="px-5 py-3 border-t border-[#1E1E1E] bg-[#0A0A0A] text-[11px] text-[#666666] flex items-center justify-between">
          <span>5 conversations saved</span>
          <span className="font-mono text-[#444444]">WikiMe v0.1</span>
        </div>
      </aside>
    </>
  );
}

export default HistoryDrawer;
