'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  apiFetch,
  generateIdempotencyKey,
  getConversation,
  getRegisteredQueryClient,
} from '@/lib/apiClient';
import { API_ENDPOINTS } from '@/lib/constants';
import type {
  ChatRequestDTO,
  ChatRequestHistoryTurnDTO,
  CitationItemDTO,
  ConversationDetailDTO,
} from '@/lib/dtos';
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

export interface UseChatStreamResult {
  isStreaming: boolean;
  streamingStatus: string | null;
  thinkingStage: ThinkingStage | null;
  streamError: string | null;
  streamErrorCode: string | null;
  sendMessage: (query: string) => Promise<void>;
  stopGeneration: () => void;
  loadConversation: (conversationId: string) => Promise<ConversationDetailDTO>;
  clearError: () => void;
}

export function useChatStream(): UseChatStreamResult {
  const isStreaming = useChatStore((s) => s.isStreaming);
  const storeConversationId = useChatStore((s) => s.conversationId);
  const setConversationId = useChatStore((s) => s.setConversationId);
  const appendUserMessage = useChatStore((s) => s.appendUserMessage);
  const appendTokenChunk = useChatStore((s) => s.appendTokenChunk);
  const addCitation = useChatStore((s) => s.addCitation);
  const commitTurn = useChatStore((s) => s.commitTurn);
  const commitClarification = useChatStore((s) => s.commitClarification);
  const setStreaming = useChatStore((s) => s.setStreaming);
  const clearStreamBuffer = useChatStore((s) => s.clearStreamBuffer);
  const setMessages = useChatStore((s) => s.setMessages);

  const [streamingStatus, setStreamingStatus] = useState<string | null>(null);
  const [thinkingStage, setThinkingStage] = useState<ThinkingStage | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamErrorCode, setStreamErrorCode] = useState<string | null>(null);

  const isStreamingRef = useRef(false);
  const thinkingStageRef = useRef<ThinkingStage | null>(null);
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
    setThinkingStage(null);
    setStreamingStatus(null);
  }, []);

  useEffect(() => {
    if (!isStreaming && !isStreamingRef.current) {
      clearThinkingState();
    }
  }, [clearThinkingState, isStreaming, storeConversationId]);

  useEffect(() => {
    return () => {
      abortedByUserRef.current = true;
      abortControllerRef.current?.abort();
      cancelScheduledFlush();
    };
  }, [cancelScheduledFlush]);

  const stopGeneration = useCallback(() => {
    if (!isStreamingRef.current && !useChatStore.getState().isStreaming) {
      return;
    }
    abortedByUserRef.current = true;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    isStreamingRef.current = false;
    flushPendingTokens();
    commitTurn();
    clearThinkingState();
  }, [clearThinkingState, commitTurn, flushPendingTokens]);

  const clearError = useCallback(() => {
    setStreamError(null);
    setStreamErrorCode(null);
  }, []);

  const loadConversation = useCallback(
    async (conversationId: string): Promise<ConversationDetailDTO> => {
      if (abortControllerRef.current) {
        abortedByUserRef.current = true;
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      cancelScheduledFlush();
      pendingTokensRef.current = '';
      isStreamingRef.current = false;
      setStreaming(false);
      clearThinkingState();
      setStreamError(null);
      setStreamErrorCode(null);
      clearStreamBuffer();

      const detail = await getConversation(conversationId);
      setConversationId(detail.id);
      setMessages(Array.isArray(detail.messages) ? detail.messages : []);
      return detail;
    },
    [
      cancelScheduledFlush,
      clearStreamBuffer,
      clearThinkingState,
      setConversationId,
      setMessages,
      setStreaming,
    ],
  );

  const sendMessage = useCallback(
    async (rawQuery: string): Promise<void> => {
      const trimmedQuery = rawQuery.trim();
      if (!trimmedQuery) return;
      if (isStreamingRef.current || useChatStore.getState().isStreaming) return;

      const conversationId = useChatStore.getState().conversationId;
      const { isIncognitoMode, isThinkModeActive } = useUIStore.getState();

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

      isStreamingRef.current = true;
      abortedByUserRef.current = false;
      pendingTokensRef.current = '';
      cancelScheduledFlush();
      setStreamError(null);
      setStreamErrorCode(null);
      thinkingStageRef.current = 'preparing';
      setThinkingStage('preparing');
      setStreamingStatus('Preparing your request');

      const controller = new AbortController();
      abortControllerRef.current = controller;

      appendUserMessage(trimmedQuery);
      setStreaming(true);

      const requestId = generateIdempotencyKey();
      const requestBody: ChatRequestDTO = {
        query: trimmedQuery,
        client_request_id: requestId,
        temporary: isIncognitoMode,
        think_mode: isThinkModeActive,
        ...(!isIncognitoMode && conversationId ? { conversation_id: conversationId } : {}),
        ...(temporaryHistory && temporaryHistory.length > 0 ? { history: temporaryHistory } : {}),
      };

      let turnCommitted = false;

      const invalidateChatCaches = () => {
        const client = getRegisteredQueryClient();
        if (client) {
          void client.invalidateQueries({ queryKey: ['conversations'] });
          void client.invalidateQueries({ queryKey: ['token-usage'] });
        }
      };

      const handleFrame = (frame: SseFrame) => {
        const parsed = parseJsonSafe(frame.data);

        switch (frame.event) {
          case 'conversation': {
            const conversationId =
              typeof parsed?.conversation_id === 'string' ? parsed.conversation_id : '';
            const chatId = typeof parsed?.chat_id === 'string' ? parsed.chat_id : '';
            if (conversationId && !isIncognitoMode) {
              setConversationId(conversationId);
              if (/^[a-f0-9]{32}$/.test(chatId) && typeof window !== 'undefined') {
                window.history.replaceState(window.history.state, '', `/chat/${chatId}`);
              }
            }
            break;
          }
          case 'status': {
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
          case 'no_answer': {
            cancelScheduledFlush();
            pendingTokensRef.current = '';
            const msg =
              typeof parsed?.message === 'string' && parsed.message.trim()
                ? parsed.message.trim()
                : NO_ANSWER_FALLBACK_MESSAGE;
            clearStreamBuffer();
            appendTokenChunk(msg);
            commitTurn();
            turnCommitted = true;
            clearThinkingState();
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
            const options = rawOptions
              .filter((opt): opt is string => typeof opt === 'string' && opt.trim().length > 0)
              .map((opt) => opt.trim())
              .slice(0, 4);

            cancelScheduledFlush();
            pendingTokensRef.current = '';
            clearStreamBuffer();
            commitClarification({
              request_id: clarificationRequestId,
              question,
              ...(options.length > 0 ? { options } : {}),
            });
            turnCommitted = true;
            clearThinkingState();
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
            const staleReasons = Array.isArray(parsed?.stale_reasons)
              ? parsed.stale_reasons.filter(
                  (item): item is string => typeof item === 'string' && item.trim().length > 0,
                )
              : undefined;
            setStreamError(errMsg);
            setStreamErrorCode(errCode);
            toast.error(errMsg);
            const errorMeta: Record<string, unknown> | undefined =
              errCode || (staleReasons && staleReasons.length > 0)
                ? {
                    ...(errCode ? { error_code: errCode } : {}),
                    ...(staleReasons && staleReasons.length > 0
                      ? { stale_reasons: staleReasons }
                      : {}),
                  }
                : undefined;
            commitTurn(errorMeta);
            turnCommitted = true;
            clearThinkingState();
            break;
          }
          case 'done': {
            flushPendingTokens();
            if (
              typeof parsed?.conversation_id === 'string' &&
              parsed.conversation_id &&
              !isIncognitoMode
            ) {
              setConversationId(parsed.conversation_id);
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

            let mergedMetadata: Record<string, unknown> | undefined;
            if (rawMeta || disclaimer || doneErrorCode || deliveryStatus) {
              mergedMetadata = {
                ...(rawMeta ?? {}),
                ...(disclaimer && !rawMeta?.snapshot_disclaimer
                  ? { snapshot_disclaimer: disclaimer }
                  : {}),
                ...(doneErrorCode && !rawMeta?.error_code ? { error_code: doneErrorCode } : {}),
                ...(deliveryStatus && !rawMeta?.delivery_status
                  ? { delivery_status: deliveryStatus }
                  : {}),
              };
            }

            if (!turnCommitted) {
              commitTurn(mergedMetadata);
              turnCommitted = true;
            }
            clearThinkingState();
            invalidateChatCaches();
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
          },
          body: JSON.stringify(requestBody),
          signal: controller.signal,
        });

        if (!response.ok) {
          const errMsg = await extractHttpErrorMessage(response);
          setStreamError(errMsg);
          toast.error(errMsg);
          clearStreamBuffer();
          setStreaming(false);
          clearThinkingState();
          turnCommitted = true;
          return;
        }

        const parser = new SseFrameParser();

        if (response.body && typeof response.body.getReader === 'function') {
          const reader = response.body.getReader();
          const decoder = new TextDecoder('utf-8');

          while (true) {
            const { value, done } = await reader.read();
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
            for (const frame of parser.feed(chunkText)) {
              handleFrame(frame);
            }
          }
        } else {
          const text = await response.text();
          for (const frame of parser.feed(text)) {
            handleFrame(frame);
          }
          for (const frame of parser.flush()) {
            handleFrame(frame);
          }
        }

        if (!turnCommitted && !abortedByUserRef.current) {
          flushPendingTokens();
          commitTurn();
          turnCommitted = true;
          clearThinkingState();
        }
      } catch (err) {
        const isAbort =
          abortedByUserRef.current || (err instanceof Error && err.name === 'AbortError');
        if (isAbort) {
          flushPendingTokens();
          if (!turnCommitted) {
            commitTurn();
            turnCommitted = true;
          }
          clearThinkingState();
        } else {
          flushPendingTokens();
          const errMsg =
            err instanceof Error && err.message ? err.message : 'Unable to complete chat request.';
          setStreamError(errMsg);
          toast.error(errMsg);
          if (!turnCommitted) {
            commitTurn();
            turnCommitted = true;
          }
          clearThinkingState();
        }
      } finally {
        isStreamingRef.current = false;
        abortControllerRef.current = null;
        setStreaming(false);
      }
    },
    [
      addCitation,
      appendTokenChunk,
      appendUserMessage,
      cancelScheduledFlush,
      clearStreamBuffer,
      clearThinkingState,
      commitClarification,
      commitTurn,
      flushPendingTokens,
      scheduleTokenAppend,
      setConversationId,
      setStreaming,
    ],
  );

  return {
    isStreaming,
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
