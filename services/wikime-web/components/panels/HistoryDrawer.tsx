'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  Clock,
  Loader2,
  MessageSquare,
  RefreshCw,
  SquarePen,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { useElasticOverscroll } from '@/hooks/useElasticOverscroll';
import { deleteConversation, getConversation, listConversations } from '@/lib/apiClient';
import type { ConversationDTO } from '@/lib/dtos';
import { matchesConversationId, toChatRouteId } from '@/lib/ingestDisplay';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

function formatConversationTime(item: ConversationDTO): string {
  const iso = item.last_message_at || item.updated_at || item.created_at || item.timestamp;
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  } catch {
    return iso;
  }
}

export function HistoryDrawer() {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();

  const isHistoryDrawerOpen = useUIStore((state) => state.isHistoryDrawerOpen);
  const setHistoryDrawerOpen = useUIStore((state) => state.setHistoryDrawerOpen);
  const workspaceId = useAuthStore((state) => state.workspaceId);

  const activeConversationId = useChatStore((state) => state.conversationId);
  const resetChat = useChatStore((state) => state.resetChat);
  const markUploadsCleared = useChatStore((state) => state.markUploadsCleared);
  const setConversationId = useChatStore((state) => state.setConversationId);
  const setMessages = useChatStore((state) => state.setMessages);
  const clearStreamBuffer = useChatStore((state) => state.clearStreamBuffer);
  const setStreaming = useChatStore((state) => state.setStreaming);

  const [loadingId, setLoadingId] = useState<string | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const scrollContentRef = useRef<HTMLDivElement>(null);

  useElasticOverscroll(scrollContainerRef, {
    targetRef: scrollContentRef,
    enabled: isHistoryDrawerOpen,
  });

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

  const conversationsQuery = useQuery({
    queryKey: ['conversations', workspaceId],
    queryFn: ({ signal }) => listConversations(signal),
    enabled: isHistoryDrawerOpen,
  });

  const deleteMutation = useMutation({
    mutationFn: (conversationId: string) => deleteConversation(conversationId),
    onSuccess: (_res, conversationId) => {
      if (matchesConversationId(activeConversationId, conversationId)) {
        resetChat();
        if (pathname?.startsWith('/chat/')) {
          router.push('/chat');
        }
      }
      toast.success('Conversation deleted');
      void queryClient.invalidateQueries({ queryKey: ['conversations'] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : 'Unable to delete conversation.');
    },
  });

  const handleNewChat = () => {
    const unassociatedIds = Object.values(useIngestStore.getState().drafts)
      .filter((d) => !d.conversation_id)
      .map((d) => d.ingest_id);
    markUploadsCleared(unassociatedIds);
    resetChat();
    setHistoryDrawerOpen(false);
    if (pathname !== '/chat') {
      router.push('/chat');
    }
  };

  const handleSelectSession = async (item: ConversationDTO) => {
    if (loadingId) return;
    setLoadingId(item.id);
    try {
      const detail = await getConversation(item.id);
      const targetChatId = detail.chat_id ?? item.chat_id ?? toChatRouteId(detail.id);
      setStreaming(false);
      clearStreamBuffer();
      setConversationId(detail.id, targetChatId);
      setMessages(Array.isArray(detail.messages) ? detail.messages : []);
      if (Array.isArray(detail.ingests) && detail.ingests.length > 0) {
        useIngestStore.getState().setDrafts(detail.ingests);
      }
      setHistoryDrawerOpen(false);
      const targetPath = `/chat/${targetChatId}`;
      if (pathname !== targetPath) {
        router.push(targetPath);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to load conversation.');
    } finally {
      setLoadingId(null);
    }
  };

  const conversations = conversationsQuery.data ?? [];

  return (
    <MotionDialog
      open={isHistoryDrawerOpen}
      onOpenChange={setHistoryDrawerOpen}
      title="Conversations History"
      side
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Conversations History"
        className={cn(
          'fixed top-0 left-0 bottom-0 w-80 h-dvh max-w-[90vw] z-50 bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col',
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
                strokeWidth={2}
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
              <X className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* List of Server Conversations */}
        <div ref={scrollContainerRef} className="flex-1 overflow-y-auto px-4 py-3">
          <div ref={scrollContentRef} className="space-y-2">
            <div className="pb-1 font-medium text-xs text-[var(--text-muted)]">Recent chats</div>

            {conversationsQuery.isLoading ? (
              <div className="py-12 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
                <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
                <span>Loading conversations...</span>
              </div>
            ) : conversationsQuery.isError ? (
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
                    {conversationsQuery.error instanceof Error
                      ? conversationsQuery.error.message
                      : 'Unable to load conversations.'}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => void conversationsQuery.refetch()}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
                >
                  <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                  <span>Retry</span>
                </button>
              </div>
            ) : conversations.length === 0 ? (
              <div className="wm-empty-enter py-12 text-center space-y-2 text-xs text-[var(--text-muted)]">
                <MessageSquare
                  className="w-5 h-5 mx-auto text-[var(--text-muted)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <p className="text-sm font-medium text-[var(--text-secondary)]">
                  No conversations yet.
                </p>
                <p>Start a chat to save questions and cited answers here.</p>
              </div>
            ) : (
              conversations.map((item) => {
                const isSelected = activeConversationId === item.id;
                const isLoadingItem = loadingId === item.id;
                return (
                  <div
                    key={item.id}
                    className={cn(
                      'flex items-start gap-1 rounded-lg border transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none group',
                      isSelected
                        ? 'bg-[var(--bg-card)] border-[var(--border-strong)]'
                        : 'border-transparent hover:bg-[var(--bg-card)] hover:border-[var(--border-hairline)]',
                    )}
                  >
                    <button
                      type="button"
                      disabled={loadingId !== null}
                      onClick={() => void handleSelectSession(item)}
                      className="flex-1 min-w-0 text-left p-3 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] rounded-lg disabled:opacity-60"
                    >
                      <div className="flex items-start gap-3">
                        <div className="p-2 rounded-lg bg-[var(--bg-card)] group-hover:bg-[var(--bg-raised)] text-[var(--text-muted)] group-hover:text-[var(--text-secondary)] shrink-0">
                          {isLoadingItem ? (
                            <Loader2
                              className="w-4 h-4 animate-spin"
                              strokeWidth={2}
                              aria-hidden="true"
                            />
                          ) : (
                            <MessageSquare className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
                          )}
                        </div>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium text-[var(--text-primary)] truncate leading-snug">
                            {item.title}
                          </p>
                          {item.preview && (
                            <p className="text-xs text-[var(--text-secondary)] truncate mt-1 leading-snug">
                              {item.preview}
                            </p>
                          )}
                          <div className="flex items-center gap-2 mt-2 text-xs text-[var(--text-muted)] tabular-nums">
                            <Clock
                              className="w-3.5 h-3.5 text-[var(--text-muted)]"
                              strokeWidth={2}
                              aria-hidden="true"
                            />
                            <span>{formatConversationTime(item)}</span>
                          </div>
                        </div>
                      </div>
                    </button>

                    <button
                      type="button"
                      onClick={() => deleteMutation.mutate(item.id)}
                      disabled={deleteMutation.isPending}
                      aria-label={`Delete conversation ${item.title}`}
                      title="Delete conversation"
                      className="mt-2.5 mr-2 h-7 w-7 flex items-center justify-center rounded-md text-[var(--text-muted)] hover:text-[var(--semantic-negative-text,#ff8a8d)] hover:bg-[var(--bg-raised)] cursor-pointer shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] disabled:opacity-50"
                    >
                      <Trash2 className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between gap-2">
          <span className="font-sans tabular-nums">
            {conversations.length} {conversations.length === 1 ? 'conversation' : 'conversations'}
          </span>
          <span className="font-sans tabular-nums text-[var(--text-muted)]">WikiMe</span>
        </div>
      </aside>
    </MotionDialog>
  );
}

export default HistoryDrawer;
