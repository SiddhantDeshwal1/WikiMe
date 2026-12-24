'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';
import { apiFetch, generateIdempotencyKey, getRegisteredQueryClient } from '@/lib/apiClient';
import {
  abortActiveStream,
  beginManagedStream,
  isAbortLikeError,
  isStreamGenerationActive,
  releaseStreamLock,
  switchToConversation,
} from '@/lib/chatStreamManager';
import { API_ENDPOINTS } from '@/lib/constants';
import type {
  ChatIntent,
  ChatRequestDTO,
  ChatRequestHistoryTurnDTO,
  ChatResponseMode,
  CitationItemDTO,
  ConversationDetailDTO,
  EffortLevel,
  ModelProfileId,
} from '@/lib/dtos';
import { toChatRouteId } from '@/lib/ingestDisplay';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

export interface SseFrame {
  event: string;
  data: string;
}

/**
 * Stateful incremental parser for Server-Sent Events (SSE) over ReadableStream chunks.
 * Handles split lines across chunk boundaries, multi-line `data:` fields, and comment keep-alives.
 */
export class SseFrameParser {
  private buffer = '';
  private currentEvent = 'message';
  private currentDataLines: string[] = [];

  feed(chunk: string): SseFrame[] {
    if (!chunk) return [];
    this.buffer += chunk.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

    const frames: SseFrame[] = [];
    let newlineIdx = this.buffer.indexOf('\n');

    while (newlineIdx !== -1) {
      const line = this.buffer.slice(0, newlineIdx);
      this.buffer = this.buffer.slice(newlineIdx + 1);
      const emitted = this.processLine(line);
      if (emitted) {
        frames.push(emitted);
      }
      newlineIdx = this.buffer.indexOf('\n');
    }

    return frames;
  }

  flush(): SseFrame[] {
    const frames: SseFrame[] = [];
    if (this.buffer.length > 0) {
      const emitted = this.processLine(this.buffer);
      this.buffer = '';
      if (emitted) {
        frames.push(emitted);
      }
    }
    const finalFrame = this.dispatchFrame();
    if (finalFrame) {
      frames.push(finalFrame);
    }
    return frames;
  }

  private processLine(line: string): SseFrame | null {
    if (line === '') {
      return this.dispatchFrame();
    }

    if (line.startsWith(':')) {
      return null;
    }

    const colonIdx = line.indexOf(':');
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }

    if (field === 'event') {
      this.currentEvent = value || 'message';
    } else if (field === 'data') {
      this.currentDataLines.push(value);
    }

    return null;
  }

  private dispatchFrame(): SseFrame | null {
    if (this.currentDataLines.length === 0 && this.currentEvent === 'message') {
      return null;
    }
    const frame: SseFrame = {
      event: this.currentEvent || 'message',
      data: this.currentDataLines.join('\n'),
    };
    this.currentEvent = 'message';
    this.currentDataLines = [];
    return frame;
  }
}

export const NO_ANSWER_FALLBACK_MESSAGE = 'Nothing found in your saved knowledge.';
export const EMPTY_STREAM_ERROR_MESSAGE =
  'The response ended unexpectedly before completing. Please retry.';

function parseJsonSafe(raw: string): Record<string, unknown> | null {
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return null;
  } catch {
    return null;
  }
}

async function extractHttpErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as Record<string, unknown> | null;
    if (body && typeof body === 'object') {
      const detail = body.detail;
      if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        const msg = (detail as Record<string, unknown>).message;
        if (typeof msg === 'string' && msg.trim()) return msg;
      }
      if (typeof detail === 'string' && detail.trim()) return detail;
      if (typeof body.message === 'string' && body.message.trim()) return body.message;
    }
  } catch {
    // Fallback to status message below
  }
  return `Chat request failed with status ${response.status}.`;
}

export type ThinkingStage =
  | 'preparing'
  | 'understanding'
  | 'retrieving'
  | 'checking_evidence'
  | 'generating'
  | 'verifying'
  | 'unknown';

const STAGE_ORDER: Record<Exclude<ThinkingStage, 'unknown'>, number> = {
  preparing: 0,
  understanding: 1,
  retrieving: 2,
  checking_evidence: 3,
  generating: 4,
  verifying: 5,
};

function resolveStatusStage(parsed: Record<string, unknown> | null): ThinkingStage {
  const rawStage = typeof parsed?.stage === 'string' ? parsed.stage.trim().toLowerCase() : '';
  if (
    rawStage === 'preparing' ||
    rawStage === 'understanding' ||
    rawStage === 'retrieving' ||
    rawStage === 'checking_evidence' ||
    rawStage === 'generating' ||
    rawStage === 'verifying'
  ) {
    return rawStage;
  }
  if (rawStage) {
    return 'unknown';
  }

  const rawMessage = typeof parsed?.message === 'string' ? parsed.message.trim().toLowerCase() : '';
  if (rawMessage.startsWith('understanding')) {
    return 'understanding';
  }
  if (rawMessage === 'retrieving saved knowledge...' || rawMessage.startsWith('retrieving')) {
    return 'retrieving';
  }
  if (rawMessage.startsWith('checking evidence')) {
    return 'checking_evidence';
  }
  if (
    rawMessage === 'generating grounded answer...' ||
    rawMessage === 'generating answer...' ||
    rawMessage.startsWith('generating') ||
    rawMessage.startsWith('drafting grounded answer')
  ) {
    return 'generating';
  }
  if (rawMessage.startsWith('verifying')) {
    return 'verifying';
  }

  return 'unknown';
}

function drainRemainingStream(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  parser: SseFrameParser,
  decoder: TextDecoder,
  isStale: () => boolean,
  onTrailingDone: (frame: SseFrame) => void,
): void {
  void (async () => {
    try {
      while (true) {
        if (isStale()) {
          await reader.cancel().catch(() => {});
          return;
        }
        const { value, done } = await reader.read();
        if (isStale()) {
          await reader.cancel().catch(() => {});
          return;
        }
        if (done) {
          const tail = decoder.decode();
          for (const frame of parser.feed(tail)) {
            if (frame.event === 'done') onTrailingDone(frame);
          }
          for (const frame of parser.flush()) {
            if (frame.event === 'done') onTrailingDone(frame);
          }
          return;
        }
        const chunkText = decoder.decode(value, { stream: true });
        for (const frame of parser.feed(chunkText)) {
          if (frame.event === 'done') onTrailingDone(frame);
        }
      }
    } catch {
      // Trailing bytes after a terminal SSE event must never disrupt completed UI state.
    }
  })();
}

export interface SendMessageOptions {
  modelProfile?: ModelProfileId;
  effort?: EffortLevel;
  allowGeneralKnowledge?: boolean;
  retryClientRequestId?: string;
}

export interface UseChatStreamResult {
  isStreaming: boolean;
  isPendingIntent: boolean;
  showProgress: boolean;
  intent: ChatIntent | null;
  responseMode: ChatResponseMode | null;
  knowledgeStatus: string | null;
  outsideNotes: boolean;
  streamingStatus: string | null;
  thinkingStage: ThinkingStage | null;
  streamError: string | null;
  streamErrorCode: string | null;
  sendMessage: (query: string, options?: SendMessageOptions) => Promise<void>;
  stopGeneration: () => void;
  loadConversation: (conversationId: string) => Promise<ConversationDetailDTO | null>;
  clearError: () => void;
}

export function useChatStream(): UseChatStreamResult {
  const router = useRouter();

  const isStreaming = useChatStore((s) => s.isStreaming);
  const storeConversationId = useChatStore((s) => s.conversationId);
  const setConversationId = useChatStore((s) => s.setConversationId);
  const beginOptimisticTurn = useChatStore((s) => s.beginOptimisticTurn);
  const markTurnAccepted = useChatStore((s) => s.markTurnAccepted);
  const markTurnStreaming = useChatStore((s) => s.markTurnStreaming);
  const rollbackUnacceptedTurn = useChatStore((s) => s.rollbackUnacceptedTurn);
  const failAcceptedTurn = useChatStore((s) => s.failAcceptedTurn);
  const patchLastAssistantMetadata = useChatStore((s) => s.patchLastAssistantMetadata);
  const appendTokenChunk = useChatStore((s) => s.appendTokenChunk);
  const addCitation = useChatStore((s) => s.addCitation);
  const commitTurn = useChatStore((s) => s.commitTurn);
  const commitClarification = useChatStore((s) => s.commitClarification);
  const commitSaveProposal = useChatStore((s) => s.commitSaveProposal);
  const setStreaming = useChatStore((s) => s.setStreaming);
  const clearStreamBuffer = useChatStore((s) => s.clearStreamBuffer);

  const [isPendingIntent, setIsPendingIntent] = useState(false);
  const [showProgress, setShowProgress] = useState(false);
  const [intent, setIntent] = useState<ChatIntent | null>(null);
  const [responseMode, setResponseMode] = useState<ChatResponseMode | null>(null);
  const [knowledgeStatus, setKnowledgeStatus] = useState<string | null>(null);
  const [outsideNotes, setOutsideNotes] = useState(false);
  const [streamingStatus, setStreamingStatus] = useState<string | null>(null);
  const [thinkingStage, setThinkingStage] = useState<ThinkingStage | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamErrorCode, setStreamErrorCode] = useState<string | null>(null);

  const isStreamingRef = useRef(false);
  const thinkingStageRef = useRef<ThinkingStage | null>(null);
  const showProgressRef = useRef(false);
  const intentReceivedRef = useRef(false);
  const streamGenerationRef = useRef(0);
  const activeManagerGenRef = useRef<number | null>(null);
  const lastHandledResetVersionRef = useRef(useChatStore.getState().streamResetVersion);
  const activeRequestIdRef = useRef<string | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const abortedByUserRef = useRef(false);
  const pendingTokensRef = useRef('');
  const flushScheduledRef = useRef<{ type: 'raf' | 'timeout'; id: number } | null>(null);

  const cancelScheduledFlush = useCallback(() => {
    const scheduled = flushScheduledRef.current;
    if (!scheduled) return;
    if (scheduled.type === 'raf' && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(scheduled.id);
    } else if (scheduled.type === 'timeout') {
      clearTimeout(scheduled.id);
    }
    flushScheduledRef.current = null;
  }, []);

  const flushPendingTokens = useCallback(() => {
    cancelScheduledFlush();
    const chunk = pendingTokensRef.current;
    if (chunk) {
      pendingTokensRef.current = '';
      appendTokenChunk(chunk);
    }
  }, [appendTokenChunk, cancelScheduledFlush]);

  const scheduleTokenAppend = useCallback(
    (token: string) => {
      pendingTokensRef.current += token;
      if (flushScheduledRef.current) return;

      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        const id = window.requestAnimationFrame(() => {
          flushScheduledRef.current = null;
          const chunk = pendingTokensRef.current;
          if (chunk) {
            pendingTokensRef.current = '';
            appendTokenChunk(chunk);
          }
        });
        flushScheduledRef.current = { type: 'raf', id };
      } else {
        const id = setTimeout(() => {
          flushScheduledRef.current = null;
          const chunk = pendingTokensRef.current;
          if (chunk) {
            pendingTokensRef.current = '';
            appendTokenChunk(chunk);
          }
        }, 16) as unknown as number;
        flushScheduledRef.current = { type: 'timeout', id };
      }
    },
    [appendTokenChunk],
  );

  const clearThinkingState = useCallback(() => {
    thinkingStageRef.current = null;
    showProgressRef.current = false;
    intentReceivedRef.current = false;
    setIsPendingIntent(false);
    setShowProgress(false);
    setIntent(null);
    setResponseMode(null);
    setKnowledgeStatus(null);
    setOutsideNotes(false);
    setThinkingStage(null);
    setStreamingStatus(null);
  }, []);

  useEffect(() => {
    if (!isStreaming && !isStreamingRef.current) {
      clearThinkingState();
    }
  }, [clearThinkingState, isStreaming, storeConversationId]);

  useEffect(() => {
    // External reset/cancel (e.g. clicking New chat or switching session in Sidebar)
    return useChatStore.subscribe((state, prevState) => {
      if (state.streamResetVersion === prevState.streamResetVersion) {
        return;
      }
      if (state.streamResetVersion === lastHandledResetVersionRef.current) {
        return;
      }
      lastHandledResetVersionRef.current = state.streamResetVersion;
      streamGenerationRef.current += 1;
      const ownedManagerGen = activeManagerGenRef.current;
      activeManagerGenRef.current = null;
      activeRequestIdRef.current = null;
      if (abortControllerRef.current) {
        abortedByUserRef.current = true;
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      if (ownedManagerGen !== null) {
        abortActiveStream(ownedManagerGen);
      }
      cancelScheduledFlush();
      pendingTokensRef.current = '';
      isStreamingRef.current = false;
      clearThinkingState();
    });
  }, [cancelScheduledFlush, clearThinkingState]);

  useEffect(() => {
    return () => {
      streamGenerationRef.current += 1;
      const ownedManagerGen = activeManagerGenRef.current;
      const ownedActiveStream = isStreamingRef.current || activeRequestIdRef.current !== null;
      activeManagerGenRef.current = null;
      activeRequestIdRef.current = null;
      abortedByUserRef.current = true;
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
      isStreamingRef.current = false;
      cancelScheduledFlush();
      if (ownedManagerGen !== null) {
        abortActiveStream(ownedManagerGen);
      }
      if (ownedActiveStream && useChatStore.getState().isStreaming) {
        useChatStore.getState().setStreaming(false);
      }
    };
  }, [cancelScheduledFlush]);

  const stopGeneration = useCallback(() => {
    if (!isStreamingRef.current && !useChatStore.getState().isStreaming) {
      return;
    }
    const requestId = activeRequestIdRef.current ?? undefined;
    const ownedManagerGen = activeManagerGenRef.current;
    streamGenerationRef.current += 1;
    activeManagerGenRef.current = null;
    activeRequestIdRef.current = null;
    abortedByUserRef.current = true;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    if (ownedManagerGen !== null) {
      abortActiveStream(ownedManagerGen);
    } else {
      abortActiveStream();
    }
    isStreamingRef.current = false;
    flushPendingTokens();
    commitTurn(undefined, {
      status: 'stopped',
      deliveryState: 'cancelled',
      clientRequestId: requestId,
    });
    clearThinkingState();
  }, [clearThinkingState, commitTurn, flushPendingTokens]);

  const clearError = useCallback(() => {
    setStreamError(null);
    setStreamErrorCode(null);
  }, []);

  const loadConversation = useCallback(
    async (conversationId: string): Promise<ConversationDetailDTO | null> => {
      streamGenerationRef.current += 1;
      activeManagerGenRef.current = null;
      activeRequestIdRef.current = null;
      if (abortControllerRef.current) {
        abortedByUserRef.current = true;
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      cancelScheduledFlush();
      pendingTokensRef.current = '';
      isStreamingRef.current = false;
      clearThinkingState();
      setStreamError(null);
      setStreamErrorCode(null);

      return switchToConversation(conversationId, { mode: 'hydrate' });
    },
    [cancelScheduledFlush, clearThinkingState],
  );

  const sendMessage = useCallback(
    async (rawQuery: string, options?: SendMessageOptions): Promise<void> => {
      const trimmedQuery = rawQuery.trim();
      if (!trimmedQuery) return;
      if (isStreamingRef.current || useChatStore.getState().isStreaming) return;

      const chatState = useChatStore.getState();
      const conversationId = chatState.conversationId;
      const myResetVersion = chatState.streamResetVersion;
      lastHandledResetVersionRef.current = myResetVersion;
      const uiState = useUIStore.getState();
      const { isIncognitoMode, isThinkModeActive } = uiState;
      const modelProfile: ModelProfileId =
        options?.modelProfile ?? uiState.modelProfile ?? 'everyday';
      const effort: EffortLevel =
        options?.effort ?? (isThinkModeActive ? 'high' : (uiState.effort ?? 'low'));

      // For temporary/incognito sessions, capture bounded recent browser-memory turns before
      // appending the new user message so follow-up clarifications preserve context without DB persistence.
      const temporaryHistory: ChatRequestHistoryTurnDTO[] | undefined = isIncognitoMode
        ? useChatStore
            .getState()
            .messages.slice(-10)
            .filter((msg) => msg.role === 'user' || msg.role === 'assistant')
            .map((msg) => {
              const isClarificationTurn =
                msg.retrieval_metadata?.interaction_kind === 'clarification' ||
                Boolean(msg.clarification);
              const retrievalMetadata = isClarificationTurn
                ? (msg.retrieval_metadata ??
                  (msg.clarification
                    ? { interaction_kind: 'clarification', clarification: msg.clarification }
                    : undefined))
                : undefined;
              return {
                role: msg.role,
                content: msg.content,
                ...(retrievalMetadata ? { retrieval_metadata: retrievalMetadata } : {}),
              };
            })
        : undefined;

      streamGenerationRef.current += 1;
      const myGen = streamGenerationRef.current;
      const { generation: myManagerGen, controller } = beginManagedStream();
      activeManagerGenRef.current = myManagerGen;
      const requestId = generateIdempotencyKey();
      activeRequestIdRef.current = requestId;

      isStreamingRef.current = true;
      abortedByUserRef.current = false;
      pendingTokensRef.current = '';
      cancelScheduledFlush();
      setStreamError(null);
      setStreamErrorCode(null);
      thinkingStageRef.current = null;
      showProgressRef.current = false;
      intentReceivedRef.current = false;
      setIsPendingIntent(true);
      setShowProgress(false);
      setIntent(null);
      setResponseMode(null);
      setKnowledgeStatus(null);
      setOutsideNotes(false);
      setThinkingStage(null);
      setStreamingStatus(null);

      abortControllerRef.current = controller;

      beginOptimisticTurn(requestId, trimmedQuery, {
        replaceClientRequestId: options?.retryClientRequestId,
      });
      setStreaming(true);

      const requestBody: ChatRequestDTO = {
        query: trimmedQuery,
        client_request_id: requestId,
        temporary: isIncognitoMode,
        think_mode: effort === 'high',
        model_profile: modelProfile,
        effort,
        ...(options?.allowGeneralKnowledge ? { allow_general_knowledge: true } : {}),
        ...(!isIncognitoMode && conversationId ? { conversation_id: conversationId } : {}),
        ...(temporaryHistory && temporaryHistory.length > 0 ? { history: temporaryHistory } : {}),
      };

      let turnCommitted = false;
      let responseAccepted = false;

      const isStaleStream = () =>
        myGen !== streamGenerationRef.current ||
        !isStreamGenerationActive(myManagerGen) ||
        myResetVersion !== useChatStore.getState().streamResetVersion;

      const isTerminalDrainingStale = () =>
        myGen !== streamGenerationRef.current ||
        myResetVersion !== useChatStore.getState().streamResetVersion;

      const releaseLockOnTerminal = () => {
        if (activeManagerGenRef.current === myManagerGen) {
          activeManagerGenRef.current = null;
        }
        if (activeRequestIdRef.current === requestId) {
          activeRequestIdRef.current = null;
        }
        if (abortControllerRef.current === controller) {
          abortControllerRef.current = null;
        }
        isStreamingRef.current = false;
        releaseStreamLock(myManagerGen);
        setStreaming(false);
        clearThinkingState();
      };

      const invalidateChatCaches = () => {
        const client = getRegisteredQueryClient();
        if (client) {
          void client.invalidateQueries({ queryKey: ['conversations'] });
          void client.invalidateQueries({ queryKey: ['token-usage'] });
        }
      };

      const applyKnowledgeStatus = (parsed: Record<string, unknown> | null) => {
        if (!parsed) return;
        const ks =
          typeof parsed.knowledge_status === 'string' && parsed.knowledge_status.trim()
            ? parsed.knowledge_status.trim().toLowerCase()
            : null;
        if (ks) {
          setKnowledgeStatus(ks);
          if (ks === 'general_fallback') {
            setOutsideNotes(true);
          }
        }
        if (typeof parsed.outside_notes === 'boolean') {
          setOutsideNotes(parsed.outside_notes);
        }
      };

      const handleTrailingDoneMetadata = (frame: SseFrame) => {
        if (isTerminalDrainingStale()) return;
        const parsed = parseJsonSafe(frame.data);
        if (!parsed) return;

        if (
          typeof parsed.conversation_id === 'string' &&
          parsed.conversation_id &&
          !isIncognitoMode
        ) {
          const explicitDoneChatId =
            typeof parsed.chat_id === 'string' && /^[a-f0-9]{32}$/i.test(parsed.chat_id)
              ? parsed.chat_id.toLowerCase()
              : undefined;
          setConversationId(parsed.conversation_id, explicitDoneChatId);
        }

        const rawMeta =
          parsed.retrieval_metadata &&
          typeof parsed.retrieval_metadata === 'object' &&
          !Array.isArray(parsed.retrieval_metadata)
            ? (parsed.retrieval_metadata as Record<string, unknown>)
            : null;
        const doneKnowledgeStatus =
          typeof parsed.knowledge_status === 'string' && parsed.knowledge_status.trim()
            ? parsed.knowledge_status.trim()
            : undefined;
        const doneOutsideNotes =
          typeof parsed.outside_notes === 'boolean' ? parsed.outside_notes : undefined;

        if (rawMeta || doneKnowledgeStatus || doneOutsideNotes !== undefined) {
          patchLastAssistantMetadata({
            ...(rawMeta ?? {}),
            ...(doneKnowledgeStatus && !rawMeta?.knowledge_status
              ? { knowledge_status: doneKnowledgeStatus }
              : {}),
            ...(doneOutsideNotes !== undefined && rawMeta?.outside_notes === undefined
              ? { outside_notes: doneOutsideNotes }
              : {}),
          });
        }
      };

      const handleFrame = (frame: SseFrame) => {
        if (turnCommitted) {
          if (frame.event === 'done') {
            handleTrailingDoneMetadata(frame);
          }
          return;
        }
        if (isStaleStream()) {
          return;
        }
        const parsed = parseJsonSafe(frame.data);

        switch (frame.event) {
          case 'conversation': {
            const nextConversationId =
              typeof parsed?.conversation_id === 'string' ? parsed.conversation_id : '';
            const chatId = typeof parsed?.chat_id === 'string' ? parsed.chat_id : '';
            const frameRequestId = typeof parsed?.request_id === 'string' ? parsed.request_id : '';
            const serverUserMessageId =
              typeof parsed?.user_message_id === 'string' ? parsed.user_message_id : undefined;
            if (frameRequestId && frameRequestId !== requestId) {
              break;
            }
            markTurnAccepted(requestId, serverUserMessageId);
            if (nextConversationId && !isIncognitoMode) {
              const explicitChatId = /^[a-f0-9]{32}$/i.test(chatId)
                ? chatId.toLowerCase()
                : undefined;
              setConversationId(nextConversationId, explicitChatId);
              const resolvedChatId =
                explicitChatId ??
                useChatStore.getState().chatId ??
                toChatRouteId(nextConversationId);
              if (/^[a-f0-9]{32}$/.test(resolvedChatId) && typeof window !== 'undefined') {
                const targetPath = `/chat/${resolvedChatId}`;
                if (window.location.pathname !== targetPath) {
                  router.replace(targetPath, { scroll: false });
                }
              }
            }
            break;
          }
          case 'intent': {
            intentReceivedRef.current = true;
            setIsPendingIntent(false);
            const nextIntent =
              typeof parsed?.intent === 'string' ? (parsed.intent as ChatIntent) : null;
            const nextResponseMode =
              typeof parsed?.response_mode === 'string'
                ? (parsed.response_mode as ChatResponseMode)
                : null;
            const nextShowProgress = Boolean(parsed?.show_progress);
            setIntent(nextIntent);
            setResponseMode(nextResponseMode);
            applyKnowledgeStatus(parsed);
            showProgressRef.current = nextShowProgress;
            setShowProgress(nextShowProgress);
            if (!nextShowProgress) {
              thinkingStageRef.current = null;
              setThinkingStage(null);
              setStreamingStatus(null);
            } else if (thinkingStageRef.current === null) {
              thinkingStageRef.current = 'understanding';
              setThinkingStage('understanding');
              setStreamingStatus('Understanding your question');
            }
            break;
          }
          case 'status': {
            setIsPendingIntent(false);
            markTurnStreaming(requestId);
            applyKnowledgeStatus(parsed);
            // If an authoritative intent event hid progress, do not flash ThoughtChain.
            if (intentReceivedRef.current && !showProgressRef.current) {
              break;
            }
            if (!showProgressRef.current) {
              showProgressRef.current = true;
              setShowProgress(true);
            }
            const msg =
              (typeof parsed?.message === 'string' && parsed.message.trim()) ||
              (typeof parsed?.stage === 'string' && parsed.stage.trim()) ||
              null;
            const nextStage = resolveStatusStage(parsed);

            if (nextStage === 'unknown') {
              thinkingStageRef.current = 'unknown';
              setThinkingStage('unknown');
              setStreamingStatus(msg || 'Working on your request');
              break;
            }

            const currentStage = thinkingStageRef.current;
            if (
              currentStage === null ||
              currentStage === 'unknown' ||
              STAGE_ORDER[nextStage] >= STAGE_ORDER[currentStage]
            ) {
              thinkingStageRef.current = nextStage;
              setThinkingStage(nextStage);
              setStreamingStatus(msg);
            }
            break;
          }
          case 'token': {
            setIsPendingIntent(false);
            markTurnStreaming(requestId);
            const token =
              typeof parsed?.token === 'string'
                ? parsed.token
                : parsed === null && frame.data
                  ? frame.data
                  : '';
            if (token) {
              scheduleTokenAppend(token);
            }
            break;
          }
          case 'citation': {
            if (parsed && typeof parsed.item_id === 'string') {
              addCitation(parsed as unknown as CitationItemDTO);
            }
            break;
          }
          case 'save_proposal': {
            const text = typeof parsed?.text === 'string' ? parsed.text.trim() : '';
            if (!text) {
              break;
            }
            const proposalRequestId =
              typeof parsed?.request_id === 'string' && parsed.request_id.trim()
                ? parsed.request_id.trim()
                : requestId;
            cancelScheduledFlush();
            pendingTokensRef.current = '';
            clearStreamBuffer();
            commitSaveProposal(
              {
                request_id: proposalRequestId,
                text,
              },
              requestId,
            );
            turnCommitted = true;
            releaseLockOnTerminal();
            invalidateChatCaches();
            break;
          }
          case 'no_answer': {
            cancelScheduledFlush();
            pendingTokensRef.current = '';
            const msg =
              typeof parsed?.message === 'string' && parsed.message.trim()
                ? parsed.message.trim()
                : NO_ANSWER_FALLBACK_MESSAGE;
            const ks =
              typeof parsed?.knowledge_status === 'string' && parsed.knowledge_status.trim()
                ? parsed.knowledge_status.trim()
                : undefined;
            clearStreamBuffer();
            appendTokenChunk(msg);
            commitTurn(ks ? { knowledge_status: ks } : undefined, { clientRequestId: requestId });
            turnCommitted = true;
            releaseLockOnTerminal();
            invalidateChatCaches();
            break;
          }
          case 'clarification': {
            const question = typeof parsed?.question === 'string' ? parsed.question.trim() : '';
            if (!question) {
              break;
            }
            const clarificationRequestId =
              typeof parsed?.request_id === 'string' && parsed.request_id.trim()
                ? parsed.request_id.trim()
                : requestId;
            const rawOptions = Array.isArray(parsed?.options) ? parsed.options : [];
            const optionsList = rawOptions
              .filter((opt): opt is string => typeof opt === 'string' && opt.trim().length > 0)
              .map((opt) => opt.trim())
              .slice(0, 4);

            cancelScheduledFlush();
            pendingTokensRef.current = '';
            clearStreamBuffer();
            commitClarification(
              {
                request_id: clarificationRequestId,
                question,
                ...(optionsList.length > 0 ? { options: optionsList } : {}),
              },
              requestId,
            );
            turnCommitted = true;
            releaseLockOnTerminal();
            invalidateChatCaches();
            break;
          }
          case 'error': {
            flushPendingTokens();
            const errMsg =
              typeof parsed?.message === 'string' && parsed.message.trim()
                ? parsed.message.trim()
                : 'Unable to generate a response.';
            const errCode =
              typeof parsed?.code === 'string' && parsed.code.trim() ? parsed.code.trim() : null;
            const retryable = parsed?.retryable !== false;
            const staleReasons = Array.isArray(parsed?.stale_reasons)
              ? parsed.stale_reasons.filter(
                  (item): item is string => typeof item === 'string' && item.trim().length > 0,
                )
              : undefined;
            setStreamError(errMsg);
            setStreamErrorCode(errCode);
            toast.error(errMsg);

            const hasBufferedContent = Boolean(useChatStore.getState().streamBuffer.trim());
            const errorMeta: Record<string, unknown> | undefined =
              errCode || (staleReasons && staleReasons.length > 0)
                ? {
                    ...(errCode ? { error_code: errCode } : {}),
                    ...(staleReasons && staleReasons.length > 0
                      ? { stale_reasons: staleReasons }
                      : {}),
                  }
                : undefined;

            if (hasBufferedContent) {
              commitTurn(errorMeta, {
                status: 'error',
                deliveryState: 'failed',
                clientRequestId: requestId,
              });
            }
            failAcceptedTurn(requestId, errMsg, retryable);
            turnCommitted = true;
            releaseLockOnTerminal();
            break;
          }
          case 'done': {
            flushPendingTokens();
            if (
              typeof parsed?.conversation_id === 'string' &&
              parsed.conversation_id &&
              !isIncognitoMode
            ) {
              const explicitDoneChatId =
                typeof parsed?.chat_id === 'string' && /^[a-f0-9]{32}$/i.test(parsed.chat_id)
                  ? parsed.chat_id.toLowerCase()
                  : undefined;
              setConversationId(parsed.conversation_id, explicitDoneChatId);
            }
            const rawMeta =
              parsed?.retrieval_metadata &&
              typeof parsed.retrieval_metadata === 'object' &&
              !Array.isArray(parsed.retrieval_metadata)
                ? (parsed.retrieval_metadata as Record<string, unknown>)
                : null;
            const disclaimer =
              typeof parsed?.snapshot_disclaimer === 'string' && parsed.snapshot_disclaimer.trim()
                ? parsed.snapshot_disclaimer.trim()
                : undefined;
            const doneErrorCode =
              typeof parsed?.error_code === 'string' && parsed.error_code.trim()
                ? parsed.error_code.trim()
                : undefined;
            const deliveryStatus =
              typeof parsed?.delivery_status === 'string' && parsed.delivery_status.trim()
                ? parsed.delivery_status.trim()
                : undefined;
            const doneKnowledgeStatus =
              typeof parsed?.knowledge_status === 'string' && parsed.knowledge_status.trim()
                ? parsed.knowledge_status.trim()
                : undefined;
            const doneOutsideNotes =
              typeof parsed?.outside_notes === 'boolean' ? parsed.outside_notes : undefined;

            let mergedMetadata: Record<string, unknown> | undefined;
            if (
              rawMeta ||
              disclaimer ||
              doneErrorCode ||
              deliveryStatus ||
              doneKnowledgeStatus ||
              doneOutsideNotes !== undefined
            ) {
              mergedMetadata = {
                ...(rawMeta ?? {}),
                ...(disclaimer && !rawMeta?.snapshot_disclaimer
                  ? { snapshot_disclaimer: disclaimer }
                  : {}),
                ...(doneErrorCode && !rawMeta?.error_code ? { error_code: doneErrorCode } : {}),
                ...(deliveryStatus && !rawMeta?.delivery_status
                  ? { delivery_status: deliveryStatus }
                  : {}),
                ...(doneKnowledgeStatus && !rawMeta?.knowledge_status
                  ? { knowledge_status: doneKnowledgeStatus }
                  : {}),
                ...(doneOutsideNotes !== undefined && rawMeta?.outside_notes === undefined
                  ? { outside_notes: doneOutsideNotes }
                  : {}),
              };
            }

            if (!turnCommitted) {
              commitTurn(mergedMetadata, { clientRequestId: requestId });
              turnCommitted = true;
              releaseLockOnTerminal();
              invalidateChatCaches();
            } else if (mergedMetadata) {
              patchLastAssistantMetadata(mergedMetadata);
            }
            break;
          }
          default:
            break;
        }
      };

      try {
        const response = await apiFetch(API_ENDPOINTS.CHAT, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream',
            'Idempotency-Key': requestId,
            'X-Request-Id': requestId,
          },
          body: JSON.stringify(requestBody),
          signal: controller.signal,
        });

        if (isStaleStream()) {
          return;
        }

        if (!response.ok) {
          const errMsg = await extractHttpErrorMessage(response);
          if (isStaleStream()) return;
          rollbackUnacceptedTurn(requestId, trimmedQuery);
          setStreamError(errMsg);
          toast.error(errMsg);
          releaseLockOnTerminal();
          turnCommitted = true;
          return;
        }

        responseAccepted = true;
        markTurnAccepted(requestId);

        const parser = new SseFrameParser();

        if (response.body && typeof response.body.getReader === 'function') {
          const reader = response.body.getReader();
          const decoder = new TextDecoder('utf-8');

          while (true) {
            const { value, done } = await reader.read();
            if (isStaleStream()) {
              try {
                await reader.cancel();
              } catch {
                // ignore cancellation error
              }
              return;
            }
            if (done) {
              const tail = decoder.decode();
              for (const frame of parser.feed(tail)) {
                handleFrame(frame);
              }
              for (const frame of parser.flush()) {
                handleFrame(frame);
              }
              break;
            }
            const chunkText = decoder.decode(value, { stream: true });
            const frames = parser.feed(chunkText);
            for (const frame of frames) {
              handleFrame(frame);
            }
            if (turnCommitted) {
              // Lock is already released on terminal SSE event; drain trailing HTTP bytes in background.
              drainRemainingStream(
                reader,
                parser,
                decoder,
                isTerminalDrainingStale,
                handleTrailingDoneMetadata,
              );
              return;
            }
          }
        } else {
          const text = await response.text();
          if (!isStaleStream()) {
            for (const frame of parser.feed(text)) {
              handleFrame(frame);
            }
            for (const frame of parser.flush()) {
              handleFrame(frame);
            }
          }
        }

        if (!isStaleStream() && !turnCommitted && !abortedByUserRef.current) {
          flushPendingTokens();
          const { streamBuffer, citations } = useChatStore.getState();
          if (streamBuffer.trim() || citations.length > 0) {
            commitTurn(undefined, { clientRequestId: requestId });
          } else {
            setStreamError(EMPTY_STREAM_ERROR_MESSAGE);
            toast.error(EMPTY_STREAM_ERROR_MESSAGE);
            failAcceptedTurn(requestId, EMPTY_STREAM_ERROR_MESSAGE, true);
          }
          turnCommitted = true;
          releaseLockOnTerminal();
        }
      } catch (err) {
        if (isStaleStream()) {
          return;
        }
        const isAbort = abortedByUserRef.current || isAbortLikeError(err);
        if (isAbort) {
          flushPendingTokens();
          if (!turnCommitted) {
            commitTurn(undefined, {
              status: 'stopped',
              deliveryState: 'cancelled',
              clientRequestId: requestId,
            });
            turnCommitted = true;
          }
          releaseLockOnTerminal();
        } else {
          flushPendingTokens();
          const errMsg =
            err instanceof Error && err.message ? err.message : 'Unable to complete chat request.';
          setStreamError(errMsg);
          toast.error(errMsg);
          if (!turnCommitted) {
            if (!responseAccepted) {
              rollbackUnacceptedTurn(requestId, trimmedQuery);
            } else {
              const hasBufferedContent = Boolean(useChatStore.getState().streamBuffer.trim());
              if (hasBufferedContent) {
                commitTurn(
                  { error_code: 'STREAM_INTERRUPTED' },
                  {
                    status: 'error',
                    deliveryState: 'failed',
                    clientRequestId: requestId,
                  },
                );
              }
              failAcceptedTurn(requestId, errMsg, true);
            }
            turnCommitted = true;
          }
          releaseLockOnTerminal();
        }
      } finally {
        if (!isStaleStream()) {
          if (activeManagerGenRef.current === myManagerGen) {
            activeManagerGenRef.current = null;
          }
          if (activeRequestIdRef.current === requestId) {
            activeRequestIdRef.current = null;
          }
          if (abortControllerRef.current === controller) {
            abortControllerRef.current = null;
          }
          isStreamingRef.current = false;
          releaseStreamLock(myManagerGen);
          setStreaming(false);
        }
      }
    },
    [
      addCitation,
      appendTokenChunk,
      beginOptimisticTurn,
      cancelScheduledFlush,
      clearStreamBuffer,
      clearThinkingState,
      commitClarification,
      commitSaveProposal,
      commitTurn,
      failAcceptedTurn,
      flushPendingTokens,
      markTurnAccepted,
      markTurnStreaming,
      patchLastAssistantMetadata,
      rollbackUnacceptedTurn,
      router,
      scheduleTokenAppend,
      setConversationId,
      setStreaming,
    ],
  );

  return {
    isStreaming,
    isPendingIntent,
    showProgress,
    intent,
    responseMode,
    knowledgeStatus,
    outsideNotes,
    streamingStatus,
    thinkingStage,
    streamError,
    streamErrorCode,
    sendMessage,
    stopGeneration,
    loadConversation,
    clearError,
  };
}
