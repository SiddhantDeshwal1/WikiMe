'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import type { ChatResponseMode, CitationItemDTO } from '@/lib/dtos';
import type { ThinkingStage } from '@/hooks/useChatStream';
import {
  ThoughtChain,
  ThoughtChainContent,
  ThoughtChainItem,
  ThoughtChainStep,
  ThoughtChainTrigger,
  type ThoughtStepStatus,
} from '@/components/ui/thought-chain';
import { CitationCardsTray } from './CitationCardsTray';

export interface StreamingMessageProps {
  content?: string;
  citations?: CitationItemDTO[];
  isPendingIntent?: boolean;
  showProgress?: boolean;
  responseMode?: ChatResponseMode | null;
  knowledgeStatus?: string | null;
  outsideNotes?: boolean;
  streamingStatus?: string | null;
  thinkingStage?: ThinkingStage | null;
  className?: string;
}

interface ResolvedThoughtStep {
  id: string;
  label: string;
  detail: string;
  status: ThoughtStepStatus;
}

const GROUNDED_STAGES = [
  'understanding',
  'retrieving',
  'checking_evidence',
  'generating',
  'verifying',
] as const;

const GENERAL_STAGES = ['understanding', 'generating'] as const;

type KnownStage = (typeof GROUNDED_STAGES)[number];

const STAGE_DEFINITIONS: Record<KnownStage, { label: string; detail: string }> = {
  understanding: {
    label: 'Understanding your question',
    detail: 'Interpreting intent and context',
  },
  retrieving: {
    label: 'Checking your saved knowledge',
    detail: 'Looking through your saved notes and documents',
  },
  checking_evidence: {
    label: 'Checking evidence sufficiency',
    detail: 'Checking whether your saved sources cover the question',
  },
  generating: {
    label: 'Preparing your answer',
    detail: 'Drafting a clear response',
  },
  verifying: {
    label: 'Verifying answer',
    detail: 'Checking accuracy and citations before displaying',
  },
};

function inferStageFromLegacyStatus(status: string | null): ThinkingStage | null {
  const normalized = status?.trim().toLowerCase() || '';
  if (!normalized) return null;
  if (normalized.includes('preparing your request') || normalized.includes('understanding')) {
    return 'understanding';
  }
  if (
    normalized.includes('retrieving') ||
    normalized.includes('searching') ||
    normalized.includes('checking your saved')
  ) {
    return 'retrieving';
  }
  if (normalized.includes('checking evidence')) return 'checking_evidence';
  if (
    normalized.includes('generating') ||
    normalized.includes('drafting') ||
    normalized.includes('preparing your answer')
  ) {
    return 'generating';
  }
  if (normalized.includes('verifying')) return 'verifying';
  return 'unknown';
}

function sanitizeUnknownStatus(status: string | null): string {
  if (!status) return 'Working on your request';
  // Guard against leaking raw internal implementation names, token budgets, or UUIDs.
  if (
    /\b(qdrant|pgvector|tsvector|bm25|rerank|token_budget|max_tokens)\b/i.test(status) ||
    /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.test(status)
  ) {
    return 'Working on your request';
  }
  return status;
}

function resolveThoughtSteps(
  thinkingStage: ThinkingStage | null | undefined,
  streamingStatus: string | null | undefined,
  responseMode: ChatResponseMode | null | undefined,
): ResolvedThoughtStep[] {
  const trimmedStatus = streamingStatus?.trim() || null;
  const inferred = thinkingStage ?? inferStageFromLegacyStatus(trimmedStatus) ?? 'understanding';
  const effectiveStage: ThinkingStage = inferred === 'preparing' ? 'understanding' : inferred;

  if (effectiveStage === 'unknown') {
    return [
      {
        id: 'unknown',
        label: sanitizeUnknownStatus(trimmedStatus),
        detail: 'Working on your request',
        status: 'active',
      },
    ];
  }

  const orderedStages: readonly KnownStage[] =
    responseMode === 'general' ? GENERAL_STAGES : GROUNDED_STAGES;

  const activeIndex = orderedStages.indexOf(effectiveStage as KnownStage);
  const resolvedIndex = activeIndex >= 0 ? activeIndex : 0;

  return orderedStages.map((stageId, index) => {
    const def = STAGE_DEFINITIONS[stageId];
    const status: ThoughtStepStatus =
      index < resolvedIndex ? 'done' : index === resolvedIndex ? 'active' : 'pending';

    return {
      id: stageId,
      label: def.label,
      detail: def.detail,
      status,
    };
  });
}

export function WikiMeAvatar({ size = 24 }: { size?: number }) {
  const isDefaultSize = size === 24;
  return (
    <div
      style={isDefaultSize ? undefined : { width: size, height: size }}
      className={`${
        isDefaultSize ? 'w-6 h-6' : ''
      } shrink-0 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] flex items-center justify-center text-[var(--text-primary)] select-none`}
      title="WikiMe"
      aria-label="WikiMe AI Avatar"
    >
      <span
        aria-hidden="true"
        className="font-[family-name:var(--font-brand-serif)] italic font-medium leading-none"
        style={{ fontSize: isDefaultSize ? 15 : Math.round(size * 0.62) }}
      >
        W
      </span>
    </div>
  );
}

export function StreamingMessage({
  content = '',
  citations = [],
  isPendingIntent = false,
  showProgress,
  responseMode = null,
  knowledgeStatus = null,
  outsideNotes = false,
  streamingStatus = null,
  thinkingStage = null,
  className = '',
}: StreamingMessageProps) {
  const hasContent = Boolean(content.trim());
  const normalizedKnowledgeStatus = knowledgeStatus?.trim().toLowerCase() ?? null;
  const isOutsideNotes = outsideNotes || normalizedKnowledgeStatus === 'general_fallback';
  const isSearchDegraded = normalizedKnowledgeStatus === 'search_degraded';
  const isNonVerifiedKnowledge =
    isOutsideNotes ||
    isSearchDegraded ||
    normalizedKnowledgeStatus === 'none' ||
    normalizedKnowledgeStatus === 'not_applicable';
  const isVerifiedGroundedStream =
    !isNonVerifiedKnowledge &&
    responseMode !== 'conversational' &&
    responseMode !== 'general' &&
    responseMode !== 'clarification' &&
    responseMode !== 'ingest' &&
    (responseMode === 'grounded' || (responseMode === null && thinkingStage === 'verifying'));
  const isProgressAllowed =
    showProgress !== undefined ? showProgress : Boolean(thinkingStage || streamingStatus?.trim());
  const shouldDisplayThoughtChain = isProgressAllowed && !hasContent;

  const hadAwaitedTokensRef = useRef(shouldDisplayThoughtChain);
  const [showThoughtChain, setShowThoughtChain] = useState(shouldDisplayThoughtChain);
  const [isExitingThoughtChain, setIsExitingThoughtChain] = useState(false);
  const [userExpandedSteps, setUserExpandedSteps] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!hasContent) {
      if (isProgressAllowed) {
        hadAwaitedTokensRef.current = true;
        setIsExitingThoughtChain(false);
        setShowThoughtChain(true);
      } else {
        hadAwaitedTokensRef.current = false;
        setIsExitingThoughtChain(false);
        setShowThoughtChain(false);
      }
      return;
    }

    if (!hadAwaitedTokensRef.current) {
      setShowThoughtChain(false);
      setIsExitingThoughtChain(false);
      return;
    }

    setIsExitingThoughtChain(true);
    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

    if (prefersReducedMotion) {
      setShowThoughtChain(false);
      setIsExitingThoughtChain(false);
      return;
    }

    const timer = window.setTimeout(() => {
      setShowThoughtChain(false);
      setIsExitingThoughtChain(false);
    }, 180);

    return () => window.clearTimeout(timer);
  }, [hasContent, isProgressAllowed]);

  const steps = useMemo(
    () => resolveThoughtSteps(thinkingStage, streamingStatus, responseMode),
    [responseMode, streamingStatus, thinkingStage],
  );

  const showNeutralPending = !hasContent && !showThoughtChain && isPendingIntent;

  return (
    <div className={`flex items-start gap-3 w-full max-w-[760px] bg-transparent ${className}`}>
      {/* 24px WikiMe avatar icon on left */}
      <div className="pt-1 shrink-0">
        <WikiMeAvatar size={24} />
      </div>

      {/* Lightweight plain-text streaming body (full markdown renders on commit in ChatMessage) */}
      <div className="flex-1 min-w-0 space-y-2">
        {showNeutralPending && (
          <div
            data-testid="chat-pending-intent"
            role="status"
            aria-label="Preparing reply"
            className="inline-flex items-center gap-1.5 py-2 px-1"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--text-muted,#85858B)] animate-pulse motion-reduce:animate-none" />
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--text-muted,#85858B)] animate-pulse [animation-delay:150ms] motion-reduce:animate-none" />
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--text-muted,#85858B)] animate-pulse [animation-delay:300ms] motion-reduce:animate-none" />
          </div>
        )}

        {showThoughtChain && (
          <div
            role={isExitingThoughtChain ? undefined : 'status'}
            aria-live={isExitingThoughtChain ? undefined : 'polite'}
            aria-hidden={isExitingThoughtChain ? 'true' : undefined}
            className={`wm-thought-exit grid transition-[grid-template-rows,opacity] duration-[180ms] ease-out motion-reduce:transition-none ${
              isExitingThoughtChain
                ? 'grid-rows-[0fr] opacity-0 pointer-events-none'
                : 'grid-rows-[1fr] opacity-100'
            }`}
          >
            <div className="overflow-hidden min-h-0">
              <ThoughtChain>
                {steps.map((step, index) => {
                  const isOpen = userExpandedSteps[step.id] ?? step.status === 'active';
                  return (
                    <ThoughtChainStep
                      key={step.id}
                      status={step.status}
                      open={isOpen}
                      defaultOpen={step.status === 'active'}
                      onOpenChange={(nextOpen: boolean) => {
                        setUserExpandedSteps((prev) => ({
                          ...prev,
                          [step.id]: nextOpen,
                        }));
                      }}
                      isLast={index === steps.length - 1}
                    >
                      <ThoughtChainTrigger>{step.label}</ThoughtChainTrigger>
                      <ThoughtChainContent>
                        <ThoughtChainItem>{step.detail}</ThoughtChainItem>
                      </ThoughtChainContent>
                    </ThoughtChainStep>
                  );
                })}
              </ThoughtChain>
            </div>
          </div>
        )}

        {hasContent && (
          <div className="space-y-1.5">
            {isVerifiedGroundedStream && (
              <div className="inline-flex items-center gap-1.5 rounded-full border border-[rgba(76,195,138,0.3)] bg-[rgba(76,195,138,0.1)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--semantic-positive,#4CC38A)]">
                <ShieldCheck className="w-3 h-3 shrink-0" strokeWidth={2} aria-hidden="true" />
                <span>Verified response</span>
              </div>
            )}
            {isOutsideNotes && (
              <div
                data-testid="streaming-outside-notes-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]"
              >
                <span>Outside your notes</span>
              </div>
            )}
            {isSearchDegraded && (
              <div
                data-testid="streaming-search-degraded-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-[rgba(245,166,35,0.35)] bg-[rgba(245,166,35,0.1)] px-2.5 py-0.5 text-[11px] font-medium text-[#f5a623]"
              >
                <span>Limited search</span>
              </div>
            )}
            <div className="text-[15px] leading-7 text-[var(--text-primary)] whitespace-pre-wrap break-words select-text">
              {content}
              <span
                className="inline-block w-[2px] h-4 bg-[var(--accent)] align-text-bottom ml-1 select-none"
                aria-label="streaming cursor"
              />
            </div>
          </div>
        )}

        {/* Collapsible citations tray if citations arrived during verified stream */}
        {!isOutsideNotes && citations && citations.length > 0 && (
          <CitationCardsTray citations={citations} />
        )}
      </div>
    </div>
  );
}

export default StreamingMessage;
