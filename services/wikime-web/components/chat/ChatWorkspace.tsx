'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { EyeOff, FileUp, MessageSquareOff, X } from 'lucide-react';
import { ChatComposer, type ChatComposerSubmitPayload } from '@/components/chat/ChatComposer';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { Hero } from '@/components/chat/Hero';
import { PlanetaryHorizonBg } from '@/components/chat/PlanetaryHorizonBg';
import { IngestReviewCard } from '@/components/ingest/IngestReviewCard';
import { useChatStream } from '@/hooks/useChatStream';
import { useIngest } from '@/hooks/useIngest';
import { DEFAULT_CHAT_CAPABILITIES, getChatCapabilities, listIngests } from '@/lib/apiClient';
import { cancelPendingConversationSwitch } from '@/lib/chatStreamManager';
import type { ChatMessageDTO, IngestDraftDTO } from '@/lib/dtos';
import {
  getIngestDisplay,
  isValidChatIdentifier,
  matchesConversationId,
} from '@/lib/ingestDisplay';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

export type WorkspaceActivity = 'idle' | 'upload_entry' | 'submitting' | 'active';

interface ActiveIngestBannerProps {
  drafts: IngestDraftDTO[];
  selectedDraft: IngestDraftDTO;
  onSelectDraft: (ingestId: string) => void;
  onDismissDraft: (ingestId: string) => void;
  className?: string;
}

function getDraftLabel(draft: IngestDraftDTO): string {
  return draft.title?.trim() || draft.sources[0]?.original_filename || 'Knowledge upload';
}

function ActiveIngestBanner({
  drafts,
  selectedDraft,
  onSelectDraft,
  onDismissDraft,
  className,
}: ActiveIngestBannerProps) {
  const canDismiss = selectedDraft.status === 'INDEXED' || selectedDraft.status === 'DISCARDED';

  return (
    <div className={cn('w-full max-w-[760px] mx-auto space-y-2 font-sans', className)}>
      {(drafts.length > 1 || canDismiss) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {drafts.length > 1 ? (
            <div className="flex flex-wrap items-center gap-1.5" aria-label="Active upload drafts">
              {drafts.map((draft) => {
                const isSelected = draft.ingest_id === selectedDraft.ingest_id;
                const display = getIngestDisplay(draft);
                return (
                  <button
                    key={draft.ingest_id}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => onSelectDraft(draft.ingest_id)}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs border cursor-pointer transition-[background-color,border-color,color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                      isSelected
                        ? 'bg-[var(--bg-raised)] border-[var(--accent)] text-[var(--text-primary)] font-medium'
                        : 'bg-[var(--bg-card)] border-[var(--border-hairline)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                    )}
                  >
                    <span className="truncate max-w-[160px]">{getDraftLabel(draft)}</span>
                    <span className="font-sans tabular-nums text-[10px] text-[var(--text-muted)]">
                      {display.displayStage}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <div />
          )}

          {canDismiss && (
            <button
              type="button"
              onClick={() => onDismissDraft(selectedDraft.ingest_id)}
              aria-label="Dismiss completed upload"
              className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] bg-[var(--bg-card)] hover:bg-[var(--bg-raised)] border border-[var(--border-hairline)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <X className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
              <span>Dismiss</span>
            </button>
          )}
        </div>
      )}

      <IngestReviewCard draft={selectedDraft} />
    </div>
  );
}

function TemporaryChatBadge() {
  return (
    <div
      role="status"
      className="inline-flex items-center gap-1.5 rounded-full border border-dashed border-[var(--accent-border,rgba(124,166,248,0.4))] bg-[var(--accent-soft,rgba(75,131,242,0.12))] px-3 py-1 text-xs font-sans text-[var(--accent-ring,#7CA6F8)]"
    >
      <EyeOff className="w-3.5 h-3.5 shrink-0" strokeWidth={2} aria-hidden="true" />
      <span>Temporary chat — not saved to history</span>
    </div>
  );
}

function UploadEntryHint({
  hasAttachments,
  onCancel,
}: {
  hasAttachments: boolean;
  onCancel: () => void;
}) {
  return (
    <div
      data-testid="upload-entry-hint"
      className="w-full max-w-[760px] mx-auto px-4 sm:px-6 pt-10 pb-4 font-sans"
    >
      <div className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)]/90 px-4 py-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--accent-ring,#7CA6F8)]">
            <FileUp className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <p className="text-sm font-medium text-[var(--text-primary)]">
              Drop files or type notes to save to your memory
            </p>
            <p className="text-xs text-[var(--text-secondary)]">
              {hasAttachments
                ? 'Add optional notes below and press Send to begin review.'
                : 'Attach PDF, DOCX, Markdown, TXT, code files, Dockerfile, or Makefile — up to 5 files (25 MiB total).'}
            </p>
          </div>
        </div>
        {!hasAttachments && (
          <button
            type="button"
            onClick={onCancel}
            className="inline-flex items-center rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            Cancel
          </button>
        )}
      </div>
    </div>
  );
}

export interface ChatWorkspaceProps {
  routeChatId?: string;
}

export function ChatWorkspace({ routeChatId: propRouteChatId }: ChatWorkspaceProps = {}) {
  const params = useParams<{ chatId?: string }>();
  const router = useRouter();
  const rawRouteChatId = propRouteChatId ?? params?.chatId;
  const routeChatId = typeof rawRouteChatId === 'string' ? rawRouteChatId.trim() : undefined;

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const userId = useAuthStore((s) => s.userId);
  const messages = useChatStore((s) => s.messages);
  const storeConversationId = useChatStore((s) => s.conversationId);
  const storeChatId = useChatStore((s) => s.chatId);
  const streamResetVersion = useChatStore((s) => s.streamResetVersion);
  const clearedUploadIds = useChatStore((s) => s.clearedUploadIds);
  const authExpiredMessage = useChatStore((s) => s.authExpiredMessage);
  const resetChat = useChatStore((s) => s.resetChat);
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);

  const {
    isStreaming,
    isPendingIntent,
    showProgress,
    responseMode,
    knowledgeStatus,
    outsideNotes,
    streamingStatus,
    thinkingStage,
    streamError,
    sendMessage,
    stopGeneration,
    loadConversation,
  } = useChatStream();

  const { activeDrafts, activeDraftId, setActiveDraftId, isSubmitting } = useIngest({
    autoHydrate: !routeChatId,
  });

  const [dismissedDraftIds, setDismissedDraftIds] = useState<Record<string, boolean>>({});
  const [hasSentFirstPrompt, setHasSentFirstPrompt] = useState(false);
  const [uploadEntryActive, setUploadEntryActive] = useState(false);
  const [attachedFilesCount, setAttachedFilesCount] = useState(0);
  const [unavailableChatId, setUnavailableChatId] = useState<string | null>(null);
  const [isLoadingRouteChat, setIsLoadingRouteChat] = useState(false);

  const capabilitiesQuery = useQuery({
    queryKey: ['chat-capabilities', userId],
    queryFn: ({ signal }) => getChatCapabilities(signal),
    enabled: isAuthenticated,
    staleTime: 5 * 60 * 1000,
    retry: false,
  });

  const lastHandledRouteIdRef = useRef<string | null>(null);
  const prevRouteChatIdRef = useRef<string | undefined>(routeChatId);

  useEffect(() => {
    setUploadEntryActive(false);
  }, [streamResetVersion]);

  useEffect(() => {
    if (isSubmitting) {
      setUploadEntryActive(false);
    }
  }, [isSubmitting]);

  useEffect(() => {
    const prev = prevRouteChatIdRef.current;
    prevRouteChatIdRef.current = routeChatId;
    if (prev && !routeChatId) {
      const currentStore = useChatStore.getState();
      if (!currentStore.isStreaming && matchesConversationId(currentStore.conversationId, prev)) {
        currentStore.resetChat();
      }
    }
  }, [routeChatId]);

  useEffect(() => {
    if (!routeChatId) {
      lastHandledRouteIdRef.current = null;
      setUnavailableChatId(null);
      setIsLoadingRouteChat(false);
      return;
    }

    if (!isValidChatIdentifier(routeChatId)) {
      lastHandledRouteIdRef.current = routeChatId;
      setUnavailableChatId(routeChatId);
      setIsLoadingRouteChat(false);
      return;
    }

    const currentStore = useChatStore.getState();
    const alreadyMatchesLiveStore =
      matchesConversationId(currentStore.conversationId, routeChatId) ||
      matchesConversationId(currentStore.chatId, routeChatId);

    if (alreadyMatchesLiveStore) {
      lastHandledRouteIdRef.current = routeChatId;
      setUnavailableChatId(null);
      setIsLoadingRouteChat(false);
      return;
    }

    if (lastHandledRouteIdRef.current === routeChatId) {
      return;
    }
    lastHandledRouteIdRef.current = routeChatId;

    let cancelled = false;
    let completed = false;
    setIsLoadingRouteChat(true);
    setUnavailableChatId(null);

    void loadConversation(routeChatId)
      .then(async (detail) => {
        if (cancelled) return;
        completed = true;
        if (!detail) {
          return;
        }
        if (detail.ingests === undefined) {
          try {
            const scoped = await listIngests('active', { conversationId: detail.id });
            if (!cancelled && scoped.length > 0) {
              useIngestStore.getState().setDrafts(scoped);
            }
          } catch {
            // Non-blocking fallback hydration
          }
        }
      })
      .catch(() => {
        if (!cancelled) {
          completed = true;
          setUnavailableChatId(routeChatId);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoadingRouteChat(false);
        }
      });

    return () => {
      cancelled = true;
      if (!completed && lastHandledRouteIdRef.current === routeChatId) {
        lastHandledRouteIdRef.current = null;
        cancelPendingConversationSwitch();
      }
    };
  }, [loadConversation, routeChatId]);

  const visibleDrafts = useMemo(() => {
    return activeDrafts.filter((draft) => {
      if (dismissedDraftIds[draft.ingest_id] || clearedUploadIds[draft.ingest_id]) {
        return false;
      }
      if (storeConversationId) {
        if (draft.conversation_id) {
          return matchesConversationId(draft.conversation_id, storeConversationId);
        }
        return !routeChatId;
      }
      if (routeChatId) {
        return (
          matchesConversationId(draft.conversation_id, routeChatId) ||
          matchesConversationId(draft.chat_id, routeChatId)
        );
      }
      return !draft.conversation_id;
    });
  }, [activeDrafts, clearedUploadIds, dismissedDraftIds, routeChatId, storeConversationId]);

  const selectedDraft = useMemo(
    () =>
      visibleDrafts.find((draft) => draft.ingest_id === activeDraftId) ?? visibleDrafts[0] ?? null,
    [visibleDrafts, activeDraftId],
  );

  const handleDismissDraft = useCallback((ingestId: string) => {
    setDismissedDraftIds((prev) => ({
      ...prev,
      [ingestId]: true,
    }));
  }, []);

  const handleSubmit = useCallback(
    (payload: ChatComposerSubmitPayload) => {
      if (!payload.text.trim() || useChatStore.getState().isStreaming) return false;
      setHasSentFirstPrompt(true);
      setUploadEntryActive(false);
      void sendMessage(payload.text, {
        modelProfile: payload.modelProfile,
        effort: payload.effort,
        ...(payload.allowGeneralKnowledge ? { allowGeneralKnowledge: true } : {}),
      });
      return true;
    },
    [sendMessage],
  );

  const handleClarificationSelect = useCallback(
    async (option: string) => {
      if (!option.trim()) return;
      setHasSentFirstPrompt(true);
      setUploadEntryActive(false);
      await sendMessage(option);
    },
    [sendMessage],
  );

  const handleRetryMessage = useCallback(
    (message: ChatMessageDTO) => {
      if (!message.content.trim() || useChatStore.getState().isStreaming) return;
      setHasSentFirstPrompt(true);
      setUploadEntryActive(false);
      void sendMessage(message.content, {
        retryClientRequestId: message.client_request_id ?? message.id,
      });
    },
    [sendMessage],
  );

  const handleEnterUploadEntry = useCallback(() => {
    setUploadEntryActive(true);
  }, []);

  const handleAttachmentsChange = useCallback((files: File[]) => {
    setAttachedFilesCount(files.length);
  }, []);

  const handleCancelUploadEntry = useCallback(() => {
    setUploadEntryActive(false);
  }, []);

  const handleStartNewChatFromUnavailable = useCallback(() => {
    resetChat();
    setUnavailableChatId(null);
    router.push('/chat');
  }, [resetChat, router]);

  const hasUnavailableRoute = Boolean(routeChatId && unavailableChatId === routeChatId);

  const workspaceActivity: WorkspaceActivity = useMemo(() => {
    if (hasUnavailableRoute || isLoadingRouteChat) {
      return 'active';
    }
    if (uploadEntryActive) {
      return 'upload_entry';
    }
    if (
      messages.length > 0 ||
      visibleDrafts.length > 0 ||
      isStreaming ||
      Boolean(streamError) ||
      Boolean(authExpiredMessage)
    ) {
      return 'active';
    }
    if (isSubmitting) {
      return 'submitting';
    }
    if (attachedFilesCount > 0) {
      return 'upload_entry';
    }
    return 'idle';
  }, [
    attachedFilesCount,
    authExpiredMessage,
    hasUnavailableRoute,
    isLoadingRouteChat,
    isStreaming,
    isSubmitting,
    messages.length,
    streamError,
    uploadEntryActive,
    visibleDrafts.length,
  ]);

  const isPlanetaryPaused = hasSentFirstPrompt || workspaceActivity !== 'idle';
  const showHero = workspaceActivity === 'idle';

  if (hasUnavailableRoute) {
    return (
      <div className="relative flex flex-col h-full w-full overflow-hidden text-[var(--gx-text)] font-sans">
        <PlanetaryHorizonBg className="z-0" paused />
        <div className="relative z-10 flex-1 flex flex-col items-center justify-center px-6 text-center space-y-4">
          <div className="w-11 h-11 rounded-2xl bg-[var(--bg-card)] border border-[var(--border-hairline)] flex items-center justify-center text-[var(--text-muted)]">
            <MessageSquareOff className="w-5 h-5" strokeWidth={2} aria-hidden="true" />
          </div>
          <div className="space-y-1 max-w-sm">
            <h1 className="text-lg font-medium text-[var(--text-primary)]">
              This conversation is unavailable.
            </h1>
            <p className="text-sm text-[var(--text-secondary)]">
              It may have been deleted or the link is no longer valid.
            </p>
          </div>
          <Link
            href="/chat"
            onClick={handleStartNewChatFromUnavailable}
            className="inline-flex items-center rounded-xl bg-[var(--btn-primary-bg,#EDEDED)] px-4 py-2 text-xs font-medium text-[var(--btn-primary-ink,#141415)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            Start a new chat
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div
      data-workspace-state={workspaceActivity}
      data-chat-id={storeChatId ?? undefined}
      className="relative flex flex-col h-full w-full overflow-hidden text-[var(--gx-text)] font-sans"
    >
      <PlanetaryHorizonBg className="z-0" paused={isPlanetaryPaused} />

      <div className="relative z-10 flex flex-col h-full w-full justify-between overflow-hidden bg-transparent">
        {isIncognitoMode && (
          <div className="px-4 sm:px-6 pt-2 flex justify-center shrink-0">
            <TemporaryChatBadge />
          </div>
        )}

        {showHero ? (
          <div className="flex-1 min-h-0 w-full overflow-y-auto flex flex-col items-center justify-center px-6 pt-12 pb-6">
            <Hero />
          </div>
        ) : (
          <div className="flex-1 min-h-0 w-full overflow-y-auto">
            {isLoadingRouteChat && messages.length === 0 ? (
              <div className="flex items-center justify-center py-16 text-xs text-[var(--text-muted)]">
                Loading conversation…
              </div>
            ) : null}

            {workspaceActivity === 'upload_entry' ? (
              <UploadEntryHint
                hasAttachments={attachedFilesCount > 0}
                onCancel={handleCancelUploadEntry}
              />
            ) : null}

            {workspaceActivity !== 'upload_entry' &&
              (messages.length > 0 || isStreaming || streamError || authExpiredMessage) && (
                <ChatMessageList
                  isPendingIntent={isPendingIntent}
                  showProgress={showProgress}
                  responseMode={responseMode}
                  knowledgeStatus={knowledgeStatus}
                  outsideNotes={outsideNotes}
                  streamingStatus={streamingStatus}
                  thinkingStage={thinkingStage}
                  streamError={streamError}
                  authExpiredMessage={authExpiredMessage}
                  onSelectClarificationOption={handleClarificationSelect}
                  onRetryMessage={handleRetryMessage}
                />
              )}

            {selectedDraft && (
              <div className="w-full px-4 sm:px-6 py-4 bg-transparent">
                <ActiveIngestBanner
                  drafts={visibleDrafts}
                  selectedDraft={selectedDraft}
                  onSelectDraft={setActiveDraftId}
                  onDismissDraft={handleDismissDraft}
                />
              </div>
            )}
          </div>
        )}

        {/* Single persistent ChatComposer instance across idle, upload_entry, submitting, and active */}
        <div
          className={cn(
            'relative z-20 w-full shrink-0 px-4 sm:px-6 bg-transparent',
            showHero ? 'pb-[18vh] pt-2' : 'pb-[max(1rem,env(safe-area-inset-bottom))] pt-2',
          )}
        >
          <ChatComposer
            onSubmit={handleSubmit}
            onEnterUploadEntry={handleEnterUploadEntry}
            onAttachmentsChange={handleAttachmentsChange}
            isUploadEntry={workspaceActivity === 'upload_entry'}
            capabilities={capabilitiesQuery.data ?? DEFAULT_CHAT_CAPABILITIES}
            isStreaming={isStreaming}
            onStopGeneration={stopGeneration}
          />
        </div>
      </div>
    </div>
  );
}

export default ChatWorkspace;
