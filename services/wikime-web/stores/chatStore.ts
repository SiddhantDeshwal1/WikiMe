import { create } from 'zustand';
import {
  ActionConfirmEventDTO,
  ChatDeliveryState,
  ChatMessageDTO,
  CitationItemDTO,
  ClarificationPromptDTO,
  SaveProposalDTO,
} from '@/lib/dtos';
import { toChatRouteId } from '@/lib/ingestDisplay';

function generateId(): string {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return 'msg_' + Date.now().toString(36) + '_' + Math.random().toString(36).substring(2, 7);
}

const ACTIVE_LOCAL_STATES = new Set<ChatDeliveryState>([
  'submitting',
  'accepted',
  'streaming',
  'failed',
]);

const PENDING_LOCAL_STATES = new Set<ChatDeliveryState>(['submitting', 'accepted', 'streaming']);

function matchesRequestOrId(message: ChatMessageDTO, clientRequestId: string): boolean {
  return message.client_request_id === clientRequestId || message.id === clientRequestId;
}

function updateActiveUserDeliveryState(
  messages: ChatMessageDTO[],
  nextState: ChatDeliveryState,
  clientRequestId?: string,
): ChatMessageDTO[] {
  let targetIndex = -1;

  if (clientRequestId) {
    targetIndex = messages.findIndex(
      (msg) => msg.role === 'user' && matchesRequestOrId(msg, clientRequestId),
    );
  }

  if (targetIndex === -1) {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const msg = messages[i];
      if (
        msg.role === 'user' &&
        msg.delivery_state &&
        PENDING_LOCAL_STATES.has(msg.delivery_state)
      ) {
        targetIndex = i;
        break;
      }
    }
  }

  if (targetIndex === -1) {
    return messages;
  }

  const next = messages.slice();
  next[targetIndex] = {
    ...next[targetIndex],
    delivery_state: nextState,
    ...(nextState === 'completed' || nextState === 'cancelled'
      ? { error_message: undefined, retryable: undefined }
      : {}),
  };
  return next;
}

export interface CommitTurnOptions {
  status?: string;
  deliveryState?: ChatDeliveryState;
  clientRequestId?: string;
}

export interface BeginOptimisticTurnOptions {
  replaceClientRequestId?: string;
}

export interface ChatState {
  conversationId: string | null;
  chatId: string | null;
  messages: ChatMessageDTO[];
  streamBuffer: string;
  citations: CitationItemDTO[];
  isStreaming: boolean;
  streamResetVersion: number;
  clearedUploadIds: Record<string, boolean>;
  confirmModal: ActionConfirmEventDTO | null;
  restoredDraft: string | null;
  authExpiredMessage: string | null;

  setConversationId: (conversationId: string | null, chatId?: string | null) => void;
  setChatId: (chatId: string | null) => void;
  appendUserMessage: (text: string, clientRequestId?: string) => void;
  beginOptimisticTurn: (
    clientRequestId: string,
    text: string,
    options?: BeginOptimisticTurnOptions,
  ) => void;
  markTurnAccepted: (clientRequestId: string, serverMessageId?: string) => void;
  markTurnStreaming: (clientRequestId: string) => void;
  rollbackUnacceptedTurn: (clientRequestId: string, draftText: string) => void;
  failAcceptedTurn: (clientRequestId: string, errorMessage: string, retryable?: boolean) => void;
  mergeHydratedMessages: (serverMessages: ChatMessageDTO[]) => void;
  patchLastAssistantMetadata: (patch: Record<string, unknown>) => void;
  setRestoredDraft: (draft: string | null) => void;
  clearRestoredDraft: () => void;
  setAuthExpiredMessage: (message: string | null) => void;
  appendTokenChunk: (chunk: string) => void;
  addCitation: (citation: CitationItemDTO) => void;
  commitTurn: (retrievalMetadata?: Record<string, unknown>, options?: CommitTurnOptions) => void;
  commitClarification: (clarification: ClarificationPromptDTO, clientRequestId?: string) => void;
  commitSaveProposal: (proposal: SaveProposalDTO, clientRequestId?: string) => void;
  setConfirmModal: (modal: ActionConfirmEventDTO | null) => void;
  setStreaming: (isStreaming: boolean) => void;
  cancelActiveStream: () => void;
  markUploadsCleared: (ingestIds: string[]) => void;
  resetChat: () => void;
  clearStreamBuffer: () => void;
  setMessages: (messages: ChatMessageDTO[]) => void;
}

export const useChatStore = create<ChatState>((set, get) => ({
  conversationId: null,
  chatId: null,
  messages: [],
  streamBuffer: '',
  citations: [],
  isStreaming: false,
  streamResetVersion: 0,
  clearedUploadIds: {},
  confirmModal: null,
  restoredDraft: null,
  authExpiredMessage: null,

  setConversationId: (conversationId: string | null, explicitChatId?: string | null) => {
    const current = get();
    const sameConversation =
      conversationId !== null &&
      current.conversationId !== null &&
      current.conversationId === conversationId;
    const resolvedChatId = explicitChatId
      ? explicitChatId.trim()
      : sameConversation && current.chatId
        ? current.chatId
        : conversationId
          ? toChatRouteId(conversationId)
          : null;
    set({ conversationId, chatId: resolvedChatId });
  },

  setChatId: (chatId: string | null) => {
    set({ chatId });
  },

  appendUserMessage: (text: string, clientRequestId?: string) => {
    const id = clientRequestId ?? generateId();
    const userMessage: ChatMessageDTO = {
      id,
      role: 'user',
      content: text,
      timestamp: new Date().toISOString(),
      ...(clientRequestId ? { client_request_id: clientRequestId } : {}),
    };
    set((state) => ({
      messages: [...state.messages, userMessage],
      streamBuffer: '',
      citations: [],
      authExpiredMessage: null,
    }));
  },

  beginOptimisticTurn: (
    clientRequestId: string,
    text: string,
    options?: BeginOptimisticTurnOptions,
  ) => {
    const now = new Date().toISOString();
    set((state) => {
      const targetKey = options?.replaceClientRequestId ?? clientRequestId;
      const existingIdx = state.messages.findIndex(
        (msg) => msg.role === 'user' && matchesRequestOrId(msg, targetKey),
      );

      if (existingIdx !== -1) {
        const nextMessages = state.messages.slice();
        nextMessages[existingIdx] = {
          ...nextMessages[existingIdx],
          content: text,
          timestamp: now,
          client_request_id: clientRequestId,
          delivery_state: 'submitting',
          status: undefined,
          error_message: undefined,
          retryable: undefined,
        };
        return {
          messages: nextMessages,
          streamBuffer: '',
          citations: [],
          restoredDraft: null,
          authExpiredMessage: null,
        };
      }

      const userMessage: ChatMessageDTO = {
        id: clientRequestId,
        client_request_id: clientRequestId,
        role: 'user',
        content: text,
        timestamp: now,
        delivery_state: 'submitting',
      };
      return {
        messages: [...state.messages, userMessage],
        streamBuffer: '',
        citations: [],
        restoredDraft: null,
        authExpiredMessage: null,
      };
    });
  },

  markTurnAccepted: (clientRequestId: string, serverMessageId?: string) => {
    set((state) => {
      const idx = state.messages.findIndex(
        (msg) => msg.role === 'user' && matchesRequestOrId(msg, clientRequestId),
      );
      if (idx === -1) return state;

      const current = state.messages[idx];
      const nextState: ChatDeliveryState =
        current.delivery_state === 'streaming' || current.delivery_state === 'completed'
          ? current.delivery_state
          : 'accepted';

      const nextMessages = state.messages.slice();
      nextMessages[idx] = {
        ...current,
        id: serverMessageId?.trim() ? serverMessageId.trim() : current.id,
        client_request_id: current.client_request_id ?? clientRequestId,
        delivery_state: nextState,
        error_message: undefined,
        retryable: undefined,
      };
      return { messages: nextMessages };
    });
  },

  markTurnStreaming: (clientRequestId: string) => {
    set((state) => {
      const idx = state.messages.findIndex(
        (msg) => msg.role === 'user' && matchesRequestOrId(msg, clientRequestId),
      );
      if (idx === -1) return state;

      const current = state.messages[idx];
      if (current.delivery_state === 'completed' || current.delivery_state === 'streaming') {
        return state;
      }

      const nextMessages = state.messages.slice();
      nextMessages[idx] = {
        ...current,
        delivery_state: 'streaming',
        error_message: undefined,
        retryable: undefined,
      };
      return { messages: nextMessages };
    });
  },

  rollbackUnacceptedTurn: (clientRequestId: string, draftText: string) => {
    set((state) => {
      const nextMessages = state.messages.filter((msg) => {
        if (msg.role !== 'user' || !matchesRequestOrId(msg, clientRequestId)) {
          return true;
        }
        // Only remove turns that were NOT yet accepted by the server.
        return Boolean(msg.delivery_state && msg.delivery_state !== 'submitting');
      });

      return {
        messages: nextMessages,
        streamBuffer: '',
        citations: [],
        isStreaming: false,
        restoredDraft: draftText,
      };
    });
  },

  failAcceptedTurn: (clientRequestId: string, errorMessage: string, retryable = true) => {
    set((state) => {
      const idx = state.messages.findIndex(
        (msg) => msg.role === 'user' && matchesRequestOrId(msg, clientRequestId),
      );
      if (idx === -1) {
        return {
          isStreaming: false,
          streamBuffer: '',
          citations: [],
        };
      }

      const nextMessages = state.messages.slice();
      nextMessages[idx] = {
        ...nextMessages[idx],
        delivery_state: 'failed',
        status: 'failed',
        error_message: errorMessage,
        retryable,
      };

      return {
        messages: nextMessages,
        isStreaming: false,
        streamBuffer: '',
        citations: [],
      };
    });
  },

  mergeHydratedMessages: (serverMessages: ChatMessageDTO[]) => {
    const safeServer = Array.isArray(serverMessages) ? serverMessages : [];
    const localMessages = get().messages;

    if (localMessages.length === 0) {
      set({ messages: safeServer });
      return;
    }

    const serverById = new Map<string, number>();
    const serverByRequestId = new Map<string, number>();
    safeServer.forEach((msg, index) => {
      serverById.set(msg.id, index);
      if (msg.client_request_id) {
        serverByRequestId.set(msg.client_request_id, index);
      }
    });

    const merged = safeServer.slice();
    const unmatchedLocalActive: ChatMessageDTO[] = [];

    for (const localMsg of localMessages) {
      const matchedIndex =
        (localMsg.client_request_id
          ? serverByRequestId.get(localMsg.client_request_id)
          : undefined) ?? serverById.get(localMsg.id);

      if (matchedIndex !== undefined) {
        const serverMsg = merged[matchedIndex];
        const localState = localMsg.delivery_state;
        const hasAssistantReplyAfter = merged
          .slice(matchedIndex + 1)
          .some((candidate) => candidate.role === 'assistant');

        if (localState === 'failed' && !hasAssistantReplyAfter) {
          merged[matchedIndex] = {
            ...serverMsg,
            client_request_id: serverMsg.client_request_id ?? localMsg.client_request_id,
            delivery_state: 'failed',
            status: 'failed',
            error_message: localMsg.error_message,
            retryable: localMsg.retryable,
          };
        } else if (localState && PENDING_LOCAL_STATES.has(localState) && !hasAssistantReplyAfter) {
          merged[matchedIndex] = {
            ...serverMsg,
            client_request_id: serverMsg.client_request_id ?? localMsg.client_request_id,
            delivery_state: localState === 'submitting' ? 'accepted' : localState,
          };
        } else if (!serverMsg.client_request_id && localMsg.client_request_id) {
          merged[matchedIndex] = {
            ...serverMsg,
            client_request_id: localMsg.client_request_id,
          };
        }
        continue;
      }

      if (localMsg.delivery_state && ACTIVE_LOCAL_STATES.has(localMsg.delivery_state)) {
        unmatchedLocalActive.push(localMsg);
      }
    }

    set({
      messages: unmatchedLocalActive.length > 0 ? [...merged, ...unmatchedLocalActive] : merged,
    });
  },

  patchLastAssistantMetadata: (patch: Record<string, unknown>) => {
    set((state) => {
      let lastAssistantIdx = -1;
      for (let i = state.messages.length - 1; i >= 0; i -= 1) {
        if (state.messages[i].role === 'assistant') {
          lastAssistantIdx = i;
          break;
        }
      }
      if (lastAssistantIdx === -1) return state;

      const current = state.messages[lastAssistantIdx];
      const existingMeta =
        current.retrieval_metadata &&
        typeof current.retrieval_metadata === 'object' &&
        !Array.isArray(current.retrieval_metadata)
          ? current.retrieval_metadata
          : {};

      const nextMessages = state.messages.slice();
      nextMessages[lastAssistantIdx] = {
        ...current,
        retrieval_metadata: { ...existingMeta, ...patch },
        ...(typeof patch.knowledge_status === 'string'
          ? { knowledge_status: patch.knowledge_status }
          : {}),
        ...(typeof patch.outside_notes === 'boolean' ? { outside_notes: patch.outside_notes } : {}),
      };
      return { messages: nextMessages };
    });
  },

  setRestoredDraft: (draft: string | null) => {
    set({ restoredDraft: draft });
  },

  clearRestoredDraft: () => {
    set({ restoredDraft: null });
  },

  setAuthExpiredMessage: (message: string | null) => {
    set({ authExpiredMessage: message });
  },

  appendTokenChunk: (chunk: string) => {
    set((state) => ({
      streamBuffer: state.streamBuffer + chunk,
    }));
  },

  addCitation: (citation: CitationItemDTO) => {
    set((state) => {
      // Deduplicate by chunk_id when available, else item_id
      const isDuplicate = state.citations.some((c) =>
        citation.chunk_id && c.chunk_id
          ? c.chunk_id === citation.chunk_id
          : c.item_id === citation.item_id,
      );
      if (isDuplicate) {
        return state;
      }
      return {
        citations: [...state.citations, citation],
      };
    });
  },

  commitTurn: (retrievalMetadata?: Record<string, unknown>, options?: CommitTurnOptions) => {
    const { streamBuffer, citations, messages } = get();
    const cleanedMetadata =
      retrievalMetadata && Object.keys(retrievalMetadata).length > 0
        ? retrievalMetadata
        : undefined;
    const isErrorTurn =
      options?.status === 'error' ||
      options?.status === 'failed' ||
      options?.deliveryState === 'failed';
    const isCancelledTurn = options?.status === 'stopped' || options?.deliveryState === 'cancelled';

    if (!streamBuffer.trim() && citations.length === 0) {
      const nextUserState: ChatDeliveryState = isErrorTurn
        ? 'failed'
        : isCancelledTurn
          ? 'cancelled'
          : 'completed';
      set({
        messages:
          isErrorTurn || isCancelledTurn
            ? updateActiveUserDeliveryState(messages, nextUserState, options?.clientRequestId)
            : messages,
        streamBuffer: '',
        citations: [],
        isStreaming: false,
      });
      return;
    }

    const knowledgeStatus =
      typeof cleanedMetadata?.knowledge_status === 'string'
        ? cleanedMetadata.knowledge_status
        : undefined;
    const outsideNotes =
      typeof cleanedMetadata?.outside_notes === 'boolean'
        ? cleanedMetadata.outside_notes
        : undefined;

    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: streamBuffer,
      timestamp: new Date().toISOString(),
      ...(options?.status ? { status: options.status } : {}),
      ...(options?.deliveryState ? { delivery_state: options.deliveryState } : {}),
      ...(knowledgeStatus ? { knowledge_status: knowledgeStatus } : {}),
      ...(outsideNotes !== undefined ? { outside_notes: outsideNotes } : {}),
      citations: citations.length > 0 && !outsideNotes ? [...citations] : undefined,
      ...(cleanedMetadata ? { retrieval_metadata: cleanedMetadata } : {}),
    };

    const userNextState: ChatDeliveryState = isErrorTurn
      ? 'failed'
      : isCancelledTurn
        ? 'cancelled'
        : 'completed';
    const updatedMessages = updateActiveUserDeliveryState(
      messages,
      userNextState,
      options?.clientRequestId,
    );

    set({
      messages: [...updatedMessages, assistantMessage],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    });
  },

  commitClarification: (clarification: ClarificationPromptDTO, clientRequestId?: string) => {
    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: clarification.question,
      status: 'clarification',
      delivery_state: 'completed',
      timestamp: new Date().toISOString(),
      clarification,
      retrieval_metadata: {
        interaction_kind: 'clarification',
        clarification,
      },
    };

    set((state) => ({
      messages: [
        ...updateActiveUserDeliveryState(state.messages, 'completed', clientRequestId),
        assistantMessage,
      ],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    }));
  },

  commitSaveProposal: (proposal: SaveProposalDTO, clientRequestId?: string) => {
    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: proposal.text,
      status: 'save_proposal',
      delivery_state: 'completed',
      timestamp: new Date().toISOString(),
      retrieval_metadata: {
        interaction_kind: 'save_proposal',
        save_proposal: proposal,
      },
    };

    set((state) => ({
      messages: [
        ...updateActiveUserDeliveryState(state.messages, 'completed', clientRequestId),
        assistantMessage,
      ],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    }));
  },

  setConfirmModal: (modal: ActionConfirmEventDTO | null) => {
    set({ confirmModal: modal });
  },

  setStreaming: (isStreaming: boolean) => {
    set({ isStreaming });
  },

  cancelActiveStream: () => {
    set((state) => ({
      isStreaming: false,
      streamBuffer: '',
      citations: [],
      streamResetVersion: state.streamResetVersion + 1,
    }));
  },

  markUploadsCleared: (ingestIds: string[]) => {
    if (ingestIds.length === 0) return;
    set((state) => {
      const next = { ...state.clearedUploadIds };
      for (const id of ingestIds) {
        next[id] = true;
      }
      return { clearedUploadIds: next };
    });
  },

  resetChat: () => {
    set((state) => ({
      conversationId: null,
      chatId: null,
      messages: [],
      streamBuffer: '',
      citations: [],
      isStreaming: false,
      streamResetVersion: state.streamResetVersion + 1,
      confirmModal: null,
      restoredDraft: null,
      authExpiredMessage: null,
    }));
  },

  clearStreamBuffer: () => {
    set({ streamBuffer: '', citations: [] });
  },

  setMessages: (messages: ChatMessageDTO[]) => {
    set({ messages });
  },
}));
