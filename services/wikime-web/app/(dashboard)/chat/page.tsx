'use client';

import React, { useCallback, useMemo, useState } from 'react';
import { EyeOff, X } from 'lucide-react';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';
import { useChatStream } from '@/hooks/useChatStream';
import { useIngest } from '@/hooks/useIngest';
import { Hero } from '@/components/chat/Hero';
import { PlanetaryHorizonBg } from '@/components/chat/PlanetaryHorizonBg';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { IngestReviewCard } from '@/components/ingest/IngestReviewCard';
import type { IngestDraftDTO } from '@/lib/dtos';
import { cn } from '@/lib/utils';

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
    <div className={cn('w-full max-w-[720px] mx-auto space-y-2', className)}>
      {(drafts.length > 1 || canDismiss) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {drafts.length > 1 ? (
            <div className="flex flex-wrap items-center gap-1.5" aria-label="Active upload drafts">
              {drafts.map((draft) => {
                const isSelected = draft.ingest_id === selectedDraft.ingest_id;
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
                      {draft.status}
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
      className="inline-flex items-center gap-1.5 rounded-full border border-dashed border-[var(--accent-border,rgba(124,166,248,0.4))] bg-[var(--accent-soft,rgba(75,131,242,0.12))] px-3 py-1 text-xs text-[var(--accent-ring,#7CA6F8)]"
    >
      <EyeOff className="w-3.5 h-3.5 shrink-0" strokeWidth={2} aria-hidden="true" />
      <span>Temporary chat — not saved to history</span>
    </div>
  );
}

export default function ChatPage() {
  const messages = useChatStore((state) => state.messages);
  const isIncognitoMode = useUIStore((state) => state.isIncognitoMode);

  const { isStreaming, streamingStatus, thinkingStage, streamError, sendMessage, stopGeneration } =
    useChatStream();

  const { activeDrafts, activeDraftId, setActiveDraftId } = useIngest({ autoHydrate: true });
  const [dismissedDraftIds, setDismissedDraftIds] = useState<Record<string, boolean>>({});
  const [hasSentFirstPrompt, setHasSentFirstPrompt] = useState(false);

  const visibleDrafts = useMemo(
    () => activeDrafts.filter((draft) => !dismissedDraftIds[draft.ingest_id]),
    [activeDrafts, dismissedDraftIds],
  );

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
    async (text: string) => {
      if (!text.trim()) return;
      setHasSentFirstPrompt(true);
      await sendMessage(text);
    },
    [sendMessage],
  );

  const isEmptyConversation = messages.length === 0 && !isStreaming && !streamError;
  const isPlanetaryPaused = hasSentFirstPrompt || messages.length > 0 || isStreaming;

  return (
    <div className="relative flex flex-col h-full w-full overflow-hidden text-[var(--gx-text)]">
      <PlanetaryHorizonBg className="z-0" paused={isPlanetaryPaused} />

      {isEmptyConversation ? (
        /* Landing View: centered hero + composer + active upload review */
        <div className="relative z-10 flex-1 min-h-0 w-full overflow-y-auto">
          <div className="min-h-full flex flex-col items-center justify-center px-6 py-12 pb-[12vh] w-full">
            {isIncognitoMode && (
              <div className="mb-4">
                <TemporaryChatBadge />
              </div>
            )}
            <Hero />
            <div className="mt-6 w-full">
              <ChatComposer
                onSubmit={handleSubmit}
                isStreaming={isStreaming}
                onStopGeneration={stopGeneration}
              />
            </div>
            {selectedDraft && (
              <ActiveIngestBanner
                className="mt-6"
                drafts={visibleDrafts}
                selectedDraft={selectedDraft}
                onSelectDraft={setActiveDraftId}
                onDismissDraft={handleDismissDraft}
              />
            )}
          </div>
        </div>
      ) : (
        /* Active Chat View: Scrollable Message Stream + Optional Active Upload Card + Docked Composer */
        <div className="relative z-10 flex flex-col h-full w-full justify-between overflow-hidden bg-transparent">
          {isIncognitoMode && (
            <div className="px-4 sm:px-6 pt-2 flex justify-center shrink-0">
              <TemporaryChatBadge />
            </div>
          )}

          <div className="flex-1 min-h-0 w-full overflow-y-auto">
            <ChatMessageList
              streamingStatus={streamingStatus}
              thinkingStage={thinkingStage}
              streamError={streamError}
              onSelectClarificationOption={handleSubmit}
            />
          </div>

          {selectedDraft && (
            <div className="w-full shrink-0 max-h-[45vh] overflow-y-auto px-4 sm:px-6 pt-2 pb-1 border-t border-[var(--border-hairline)] bg-transparent">
              <ActiveIngestBanner
                drafts={visibleDrafts}
                selectedDraft={selectedDraft}
                onSelectDraft={setActiveDraftId}
                onDismissDraft={handleDismissDraft}
              />
            </div>
          )}

          {/* Bottom docked composer container */}
          <div className="relative z-20 w-full shrink-0 px-4 sm:px-6 pb-4 pt-2 bg-transparent">
            <ChatComposer
              onSubmit={handleSubmit}
              isStreaming={isStreaming}
              onStopGeneration={stopGeneration}
            />
          </div>
        </div>
      )}
    </div>
  );
}
