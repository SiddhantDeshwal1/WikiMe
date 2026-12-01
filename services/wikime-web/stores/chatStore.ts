import { create } from 'zustand';
import { ActionConfirmEventDTO, ChatMessageDTO, CitationItemDTO } from '@/lib/dtos';

function generateId(): string {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return 'msg_' + Date.now().toString(36) + '_' + Math.random().toString(36).substring(2, 7);
}

export interface ChatState {
  messages: ChatMessageDTO[];
  streamBuffer: string;
  citations: CitationItemDTO[];
  isStreaming: boolean;
  confirmModal: ActionConfirmEventDTO | null;

  appendUserMessage: (text: string) => void;
  appendTokenChunk: (chunk: string) => void;
  addCitation: (citation: CitationItemDTO) => void;
  commitTurn: () => void;
  setConfirmModal: (modal: ActionConfirmEventDTO | null) => void;
  setStreaming: (isStreaming: boolean) => void;
  resetChat: () => void;
  clearStreamBuffer: () => void;
  setMessages: (messages: ChatMessageDTO[]) => void;
}

export const useChatStore = create<ChatState>((set, get) => ({
  messages: [],
  streamBuffer: '',
  citations: [],
  isStreaming: false,
  confirmModal: null,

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
      // Prevent duplicates by item_id
      if (state.citations.some((c) => c.item_id === citation.item_id)) {
        return state;
      }
      return {
        citations: [...state.citations, citation],
      };
    });
  },

  commitTurn: () => {
    const { streamBuffer, citations, messages } = get();
    if (!streamBuffer.trim() && citations.length === 0) {
      set({ isStreaming: false });
      return;
    }

    const assistantMessage: ChatMessageDTO = {
      id: generateId(),
      role: 'assistant',
      content: streamBuffer,
      timestamp: new Date().toISOString(),
      citations: citations.length > 0 ? [...citations] : undefined,
    };

    set({
      messages: [...messages, assistantMessage],
      streamBuffer: '',
      isStreaming: false,
      citations: [],
    });
  },

  setConfirmModal: (modal: ActionConfirmEventDTO | null) => {
    set({ confirmModal: modal });
  },

  setStreaming: (isStreaming: boolean) => {
    set({ isStreaming });
  },

  resetChat: () => {
    set({
      messages: [],
      streamBuffer: '',
      citations: [],
      isStreaming: false,
      confirmModal: null,
    });
  },

  clearStreamBuffer: () => {
    set({ streamBuffer: '', citations: [] });
  },

  setMessages: (messages: ChatMessageDTO[]) => {
    set({ messages });
  },
}));
