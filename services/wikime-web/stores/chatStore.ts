import { create } from 'zustand';
import {
  ActionConfirmEventDTO,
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

  setConversationId: (conversationId: string | null, chatId?: string | null) => void;
  setChatId: (chatId: string | null) => void;
  appendUserMessage: (text: string) => void;
  appendTokenChunk: (chunk: string) => void;
  addCitation: (citation: CitationItemDTO) => void;
  commitTurn: (retrievalMetadata?: Record<string, unknown>) => void;
  commitClarification: (clarification: ClarificationPromptDTO) => void;
  commitSaveProposal: (proposal: SaveProposalDTO) => void;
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

  setConversationId: (conversationId: string | null, explicitChatId?: string | null) => {
    const resolvedChatId = explicitChatId
      ? explicitChatId.trim()
      : conversationId
        ? toChatRouteId(conversationId)
        : null;
    set({ conversationId, chatId: resolvedChatId });
  },

  setChatId: (chatId: string | null) => {
    set({ chatId });
  },

  appendUserMessage: (text: string) => {
    const userMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'user',
      content: text,
      timestamp: new Date().toISOString(),
    };
    set((state) => ({
      messages: [...state.messages, userMessage],
      streamBuffer: '',
      citations: [],
    }));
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

  commitTurn: (retrievalMetadata?: Record<string, unknown>) => {
    const { streamBuffer, citations, messages } = get();
    if (!streamBuffer.trim() && citations.length === 0) {
      set({ isStreaming: false });
      return;
    }

    const cleanedMetadata =
      retrievalMetadata && Object.keys(retrievalMetadata).length > 0
        ? retrievalMetadata
        : undefined;

    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: streamBuffer,
      timestamp: new Date().toISOString(),
      citations: citations.length > 0 ? [...citations] : undefined,
      ...(cleanedMetadata ? { retrieval_metadata: cleanedMetadata } : {}),
    };

    set({
      messages: [...messages, assistantMessage],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    });
  },

  commitClarification: (clarification: ClarificationPromptDTO) => {
    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: clarification.question,
      status: 'clarification',
      timestamp: new Date().toISOString(),
      clarification,
      retrieval_metadata: {
        interaction_kind: 'clarification',
        clarification,
      },
    };

    set((state) => ({
      messages: [...state.messages, assistantMessage],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    }));
  },

  commitSaveProposal: (proposal: SaveProposalDTO) => {
    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: proposal.text,
      status: 'save_proposal',
      timestamp: new Date().toISOString(),
      retrieval_metadata: {
        interaction_kind: 'save_proposal',
        save_proposal: proposal,
      },
    };

    set((state) => ({
      messages: [...state.messages, assistantMessage],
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
    }));
  },

  clearStreamBuffer: () => {
    set({ streamBuffer: '', citations: [] });
  },

  setMessages: (messages: ChatMessageDTO[]) => {
    set({ messages });
  },
}));
