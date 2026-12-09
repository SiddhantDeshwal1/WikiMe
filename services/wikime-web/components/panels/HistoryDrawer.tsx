'use client';

import React, { useEffect, useCallback } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { X, SquarePen, MessageSquare, Clock } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { cn } from '@/lib/utils';
import {
  MOCK_HISTORY_CONVERSATIONS,
  buildHistorySessionMessages,
  type HistoryItem,
} from '@/lib/mockHistory';

export function HistoryDrawer() {
  const router = useRouter();
  const pathname = usePathname();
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
    if (pathname !== '/chat') {
      router.push('/chat');
    }
  };

  const handleSelectSession = (item: HistoryItem) => {
    setMessages(buildHistorySessionMessages(item));
    setHistoryDrawerOpen(false);
    if (pathname !== '/chat') {
      router.push('/chat');
    }
  };

  return (
    <>
      {/* Backdrop */}
      <div
        className={cn(
          'fixed inset-0 bg-black/60 backdrop-blur-[2px] z-40 transition-[opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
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
          'fixed top-0 left-0 bottom-0 w-80 h-screen z-50 bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col',
          'transition-[transform] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          isHistoryDrawerOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        {/* Header */}
        <div className="h-14 px-4 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2 shrink-0">
          <h2 className="text-base font-medium text-[var(--text-primary)] truncate">
            Conversations
          </h2>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleNewChat}
              className="h-8 px-3 rounded-lg bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] text-xs font-medium text-[var(--text-primary)] inline-flex items-center gap-2 transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <SquarePen
                className="w-4 h-4 text-[var(--text-secondary)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>New chat</span>
            </button>
            <button
              type="button"
              onClick={() => setHistoryDrawerOpen(false)}
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              aria-label="Close History Drawer"
            >
              <X className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* List of Mock Conversations */}
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-2">
          <div className="pb-1 font-medium text-xs text-[var(--text-muted)]">Recent chats</div>
          {MOCK_HISTORY_CONVERSATIONS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => handleSelectSession(item)}
              className="w-full text-left rounded-lg p-3 hover:bg-[var(--bg-card)] border border-transparent hover:border-[var(--border-hairline)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <div className="flex items-start gap-3">
                <div className="p-2 rounded-lg bg-[var(--bg-card)] group-hover:bg-[var(--bg-raised)] text-[var(--text-muted)] group-hover:text-[var(--text-secondary)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none shrink-0">
                  <MessageSquare className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
                </div>
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-medium text-[var(--text-primary)] truncate leading-snug">
                    {item.title}
                  </p>
                  <p className="text-xs text-[var(--text-secondary)] truncate mt-1 leading-snug">
                    {item.preview}
                  </p>
                  <div className="flex items-center gap-2 mt-2 text-xs text-[var(--text-muted)] tabular-nums">
                    <Clock
                      className="w-4 h-4 text-[var(--text-muted)]"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <span>{item.timestamp}</span>
                  </div>
                </div>
              </div>
            </button>
          ))}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between gap-2">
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
