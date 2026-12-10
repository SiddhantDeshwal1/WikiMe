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
import type { ChatRequestDTO, CitationItemDTO, ConversationDetailDTO } from '@/lib/dtos';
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

export interface UseChatStreamResult {
  isStreaming: boolean;
  streamingStatus: string | null;
  streamError: string | null;
  sendMessage: (query: string) => Promise<void>;
  stopGeneration: () => void;
  loadConversation: (conversationId: string) => Promise<ConversationDetailDTO>;
  clearError: () => void;
}

export function useChatStream(): UseChatStreamResult {
  const isStreaming = useChatStore((s) => s.isStreaming);
  const setConversationId = useChatStore((s) => s.setConversationId);
  const appendUserMessage = useChatStore((s) => s.appendUserMessage);
  const appendTokenChunk = useChatStore((s) => s.appendTokenChunk);
  const addCitation = useChatStore((s) => s.addCitation);
  const commitTurn = useChatStore((s) => s.commitTurn);
  const setStreaming = useChatStore((s) => s.setStreaming);
  const clearStreamBuffer = useChatStore((s) => s.clearStreamBuffer);
  const setMessages = useChatStore((s) => s.setMessages);

  const [streamingStatus, setStreamingStatus] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);

  const isStreamingRef = useRef(false);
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
    setStreamingStatus(null);
  }, [commitTurn, flushPendingTokens]);

  const clearError = useCallback(() => {
    setStreamError(null);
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
      setStreamingStatus(null);
      setStreamError(null);
      clearStreamBuffer();

      const detail = await getConversation(conversationId);
      setConversationId(detail.id);
      setMessages(Array.isArray(detail.messages) ? detail.messages : []);
      return detail;
    },
    [cancelScheduledFlush, clearStreamBuffer, setConversationId, setMessages, setStreaming],
  );

  const sendMessage = useCallback(
    async (rawQuery: string): Promise<void> => {
      const trimmedQuery = rawQuery.trim();
      if (!trimmedQuery) return;
      if (isStreamingRef.current || useChatStore.getState().isStreaming) return;

      const conversationId = useChatStore.getState().conversationId;
      const { isIncognitoMode, isThinkModeActive } = useUIStore.getState();

      isStreamingRef.current = true;
      abortedByUserRef.current = false;
      pendingTokensRef.current = '';
      cancelScheduledFlush();
      setStreamError(null);
      setStreamingStatus(null);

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
        ...(conversationId ? { conversation_id: conversationId } : {}),
      };

      let turnCommitted = false;

      const handleFrame = (frame: SseFrame) => {
        const parsed = parseJsonSafe(frame.data);

        switch (frame.event) {
          case 'status': {
            const msg =
              (typeof parsed?.message === 'string' && parsed.message.trim()) ||
              (typeof parsed?.stage === 'string' && parsed.stage.trim()) ||
              null;
            setStreamingStatus(msg);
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
            setStreamingStatus(null);
            break;
          }
          case 'error': {
            flushPendingTokens();
            const errMsg =
              typeof parsed?.message === 'string' && parsed.message.trim()
                ? parsed.message.trim()
                : 'Unable to generate a response.';
            setStreamError(errMsg);
            toast.error(errMsg);
            commitTurn();
            turnCommitted = true;
            setStreamingStatus(null);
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
            if (!turnCommitted) {
              commitTurn();
              turnCommitted = true;
            }
            setStreamingStatus(null);
            void getRegisteredQueryClient()?.invalidateQueries({
              queryKey: ['conversations'],
            });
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
          setStreamingStatus(null);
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
          setStreamingStatus(null);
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
          setStreamingStatus(null);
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
          setStreamingStatus(null);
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
    streamError,
    sendMessage,
    stopGeneration,
    loadConversation,
    clearError,
  };
}
