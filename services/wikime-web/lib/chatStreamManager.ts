import { getConversation } from '@/lib/apiClient';
import type { ConversationDetailDTO } from '@/lib/dtos';
import { matchesConversationId, toChatRouteId } from '@/lib/ingestDisplay';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';

export interface SwitchToConversationRouter {
  push?: (href: string) => void;
  replace?: (href: string, options?: { scroll?: boolean }) => void;
}

export interface SwitchToConversationOptions {
  /**
   * 'hydrate' merges server messages while preserving local pending/streaming/failed turns.
   * 'switch' replaces messages when switching to a different conversation, and merges when same.
   */
  mode?: 'hydrate' | 'switch';
  fallbackChatId?: string | null;
  router?: SwitchToConversationRouter;
  pathname?: string | null;
  onSuccess?: (detail: ConversationDetailDTO, targetChatId: string) => void;
}

export interface ManagedStreamHandle {
  generation: number;
  controller: AbortController;
}

let activeStreamGeneration = 0;
let activeStreamController: AbortController | null = null;
let streamLocked = false;

let switchGeneration = 0;
let activeSwitchController: AbortController | null = null;

export function beginManagedStream(): ManagedStreamHandle {
  if (activeStreamController) {
    activeStreamController.abort();
  }
  activeStreamGeneration += 1;
  const controller = new AbortController();
  activeStreamController = controller;
  streamLocked = true;
  return { generation: activeStreamGeneration, controller };
}

/**
 * Releases the stream lock immediately upon a terminal SSE event
 * without aborting the underlying HTTP reader so trailing bytes can drain asynchronously.
 */
export function releaseStreamLock(generation?: number): void {
  if (generation !== undefined && generation !== activeStreamGeneration) {
    return;
  }
  streamLocked = false;
  activeStreamController = null;
}

export function abortActiveStream(generation?: number): void {
  if (generation !== undefined && generation !== activeStreamGeneration) {
    return;
  }
  activeStreamGeneration += 1;
  const controller = activeStreamController;
  activeStreamController = null;
  streamLocked = false;
  controller?.abort();
}

export function isStreamGenerationActive(generation: number): boolean {
  return generation === activeStreamGeneration;
}

export function isManagedStreamLocked(): boolean {
  return streamLocked;
}

export function cancelPendingConversationSwitch(): void {
  switchGeneration += 1;
  const controller = activeSwitchController;
  activeSwitchController = null;
  controller?.abort();
}

export function isAbortLikeError(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError';
}

/**
 * Coordinates cancelling any active stream, aborting superseded conversation switches,
 * fetching the target conversation with AbortSignal, guarding staleness, and hydrating chatStore.
 * Returns null if this switch was aborted/superseded by a newer navigation.
 */
export async function switchToConversation(
  conversationId: string,
  options: SwitchToConversationOptions = {},
): Promise<ConversationDetailDTO | null> {
  const mode = options.mode ?? 'switch';

  // Abort any in-flight switch and active SSE stream BEFORE fetching the next conversation.
  cancelPendingConversationSwitch();
  const mySwitchGen = switchGeneration;
  const controller = new AbortController();
  activeSwitchController = controller;

  abortActiveStream();
  const chatStore = useChatStore.getState();
  const previousConversationId = chatStore.conversationId;
  const previousChatId = chatStore.chatId;
  chatStore.cancelActiveStream();
  chatStore.clearStreamBuffer();

  try {
    const detail = await getConversation(conversationId, controller.signal);

    if (mySwitchGen !== switchGeneration || controller.signal.aborted) {
      return null;
    }

    const targetChatId = detail.chat_id ?? options.fallbackChatId ?? toChatRouteId(detail.id);
    const serverMessages = Array.isArray(detail.messages) ? detail.messages : [];
    const currentChatStore = useChatStore.getState();

    const isSameConversation =
      matchesConversationId(previousConversationId, detail.id) ||
      matchesConversationId(previousChatId, targetChatId) ||
      matchesConversationId(currentChatStore.conversationId, detail.id) ||
      matchesConversationId(currentChatStore.chatId, targetChatId);

    currentChatStore.setConversationId(detail.id, targetChatId);
    currentChatStore.setAuthExpiredMessage(null);

    if (mode === 'hydrate' || isSameConversation) {
      currentChatStore.mergeHydratedMessages(serverMessages);
    } else {
      currentChatStore.setMessages(serverMessages);
    }

    if (Array.isArray(detail.ingests) && detail.ingests.length > 0) {
      useIngestStore.getState().setDrafts(detail.ingests);
    }

    options.onSuccess?.(detail, targetChatId);

    if (options.router?.push) {
      const targetPath = `/chat/${targetChatId}`;
      if (options.pathname !== targetPath) {
        options.router.push(targetPath);
      }
    }

    return detail;
  } catch (error) {
    if (mySwitchGen !== switchGeneration || controller.signal.aborted || isAbortLikeError(error)) {
      return null;
    }
    throw error;
  } finally {
    if (activeSwitchController === controller) {
      activeSwitchController = null;
    }
  }
}
