'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { CitationItemDTO } from '@/lib/dtos';
import type { ThinkingStage } from '@/hooks/useChatStream';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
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
  streamingStatus?: string | null;
  thinkingStage?: ThinkingStage | null;
  className?: string;
}

interface ResolvedThoughtStep {
  id: string;
  label: string;
  detail: string;
  status: ThoughtStepStatus;
  liveStatus?: string | null;
}

const ORDERED_STAGES = [
  'preparing',
  'understanding',
  'retrieving',
  'checking_evidence',
  'generating',
  'verifying',
] as const;
type OrderedStage = (typeof ORDERED_STAGES)[number];

const STAGE_DEFINITIONS: Record<OrderedStage, { label: string; detail: string }> = {
  preparing: {
    label: 'Preparing your request',
    detail: 'Validating query and preparing workspace context',
  },
  understanding: {
    label: 'Understanding your question',
    detail: 'Interpreting intent and clarifying key terms',
  },
  retrieving: {
    label: 'Searching saved knowledge',
    detail: 'Retrieving and ranking relevant passages from your saved notes',
  },
  checking_evidence: {
    label: 'Checking evidence sufficiency',
    detail: 'Evaluating coverage and checking for gaps across saved sources',
  },
  generating: {
    label: 'Preparing your answer',
    detail: 'Drafting a grounded response from retrieved evidence',
  },
  verifying: {
    label: 'Verifying citations and accuracy',
    detail: 'Waiting for verified answer before releasing response',
  },
};

function inferStageFromLegacyStatus(status: string | null): ThinkingStage {
  const normalized = status?.trim().toLowerCase() || '';
  if (!normalized) return 'preparing';
  if (normalized.includes('preparing')) return 'preparing';
  if (normalized.includes('understanding')) return 'understanding';
  if (normalized.includes('retrieving') || normalized.includes('searching')) return 'retrieving';
  if (normalized.includes('checking evidence')) return 'checking_evidence';
  if (normalized.includes('generating') || normalized.includes('drafting')) return 'generating';
  if (normalized.includes('verifying')) return 'verifying';
  return 'unknown';
}

function resolveThoughtSteps(
  thinkingStage: ThinkingStage | null | undefined,
  streamingStatus: string | null | undefined,
): ResolvedThoughtStep[] {
  const trimmedStatus = streamingStatus?.trim() || null;
  const effectiveStage = thinkingStage ?? inferStageFromLegacyStatus(trimmedStatus);

  if (effectiveStage === 'unknown') {
    return [
      {
        id: 'unknown',
        label: trimmedStatus || 'Working on your request',
        detail: 'Processing your request and gathering context',
        status: 'active',
        liveStatus: null,
      },
    ];
  }

  const activeIndex = ORDERED_STAGES.indexOf(effectiveStage);

  return ORDERED_STAGES.map((stageId, index) => {
    const def = STAGE_DEFINITIONS[stageId];
    const status: ThoughtStepStatus =
      index < activeIndex ? 'done' : index === activeIndex ? 'active' : 'pending';

    return {
      id: stageId,
      label: def.label,
      detail: def.detail,
      status,
      liveStatus:
        status === 'active' && trimmedStatus && trimmedStatus !== def.label ? trimmedStatus : null,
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
      <WikiMeMark size={isDefaultSize ? 16 : Math.round(size * 0.65)} />
    </div>
  );
}

export function StreamingMessage({
  content = '',
  citations = [],
  streamingStatus = null,
  thinkingStage = null,
  className = '',
}: StreamingMessageProps) {
  const hasContent = Boolean(content.trim());
  const hadAwaitedTokensRef = useRef(!hasContent);
  const [showThoughtChain, setShowThoughtChain] = useState(!hasContent);
  const [isExitingThoughtChain, setIsExitingThoughtChain] = useState(false);
  const [userExpandedSteps, setUserExpandedSteps] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!hasContent) {
      hadAwaitedTokensRef.current = true;
      setIsExitingThoughtChain(false);
      setShowThoughtChain(true);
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
  }, [hasContent]);

  const steps = useMemo(
    () => resolveThoughtSteps(thinkingStage, streamingStatus),
    [thinkingStage, streamingStatus],
  );

  return (
    <div className={`flex items-start gap-3 w-full max-w-[760px] bg-transparent ${className}`}>
      {/* 24px WikiMe avatar icon on left */}
      <div className="pt-1 shrink-0">
        <WikiMeAvatar size={24} />
      </div>

      {/* Lightweight plain-text streaming body (full markdown renders on commit in ChatMessage) */}
      <div className="flex-1 min-w-0 space-y-2">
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
                        {step.liveStatus && (
                          <ThoughtChainItem>
                            <span>{step.liveStatus}</span>
                          </ThoughtChainItem>
                        )}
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
            <div className="inline-flex items-center gap-1.5 rounded-full border border-[rgba(76,195,138,0.3)] bg-[rgba(76,195,138,0.1)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--semantic-positive,#4CC38A)]">
              <ShieldCheck className="w-3 h-3 shrink-0" strokeWidth={2} aria-hidden="true" />
              <span>Verified response</span>
            </div>
            <div className="text-[15px] leading-7 text-[var(--text-primary)] whitespace-pre-wrap break-words select-text">
              {content}
              <span
                className="inline-block w-[2px] h-4 bg-[var(--accent)] align-text-bottom ml-1 select-none"
                aria-label="streaming cursor"
              />
            </div>
          </div>
        )}

        {/* Collapsible citations tray if citations arrived during stream */}
        {citations && citations.length > 0 && <CitationCardsTray citations={citations} />}
      </div>
    </div>
  );
}

export default StreamingMessage;
