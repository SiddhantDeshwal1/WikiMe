'use client';

import React, { useCallback } from 'react';
import { useChatStore } from '@/stores/chatStore';
import { Hero } from '@/components/chat/Hero';
import { ModeSwitcher } from '@/components/chat/ModeSwitcher';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { mockAiStream } from '@/lib/mockAiStream';

export default function ChatPage() {
  const messages = useChatStore((state) => state.messages);
  const appendUserMessage = useChatStore((state) => state.appendUserMessage);
  const appendTokenChunk = useChatStore((state) => state.appendTokenChunk);
  const addCitation = useChatStore((state) => state.addCitation);
  const commitTurn = useChatStore((state) => state.commitTurn);
  const setStreaming = useChatStore((state) => state.setStreaming);

  const handleSubmit = useCallback(
    async (text: string) => {
      if (!text.trim()) return;

      // 1. Optimistically append user message turn
      appendUserMessage(text);
      setStreaming(true);

      // 2. Consume mock AI streaming tokens & citations
      try {
        await mockAiStream(
          text,
          (token) => appendTokenChunk(token),
          (citation) => addCitation(citation),
          () => {
            commitTurn();
          },
        );
      } catch (error) {
        console.error('AI Stream Error:', error);
        commitTurn();
      }
    },
    [appendUserMessage, setStreaming, appendTokenChunk, addCitation, commitTurn],
  );

  const isEmptyConversation = messages.length === 0;

  return (
    <div className="relative flex flex-col h-full w-full overflow-hidden text-[var(--gx-text)]">
      {isEmptyConversation && (
        <div className="gx-glow pointer-events-none absolute inset-0" aria-hidden="true" />
      )}
      {isEmptyConversation ? (
        /* Landing View: centered hero + composer + mode switcher over the ambient glow */
        <div className="relative flex-1 min-h-0 w-full overflow-y-auto">
          <div className="min-h-full flex flex-col items-center justify-center px-6 py-12 pb-[15vh] w-full">
            <Hero />
            <div className="mt-6 w-full">
              <ChatComposer onSubmit={handleSubmit} autoFocus />
            </div>
            <ModeSwitcher className="mt-4" />
          </div>
        </div>
      ) : (
        /* Active Chat View: Scrollable Message Stream + Docked Bottom Composer */
        <div className="relative flex flex-col h-full w-full justify-between overflow-hidden bg-[var(--gx-canvas)]">
          {/* Scrollable conversational turn list */}
          <div className="flex-1 min-h-0 w-full overflow-y-auto">
            <ChatMessageList />
          </div>

          {/* Bottom docked composer container */}
          <div className="w-full shrink-0 px-4 sm:px-6 pb-4 pt-2 bg-[var(--gx-canvas)] z-20">
            <ChatComposer onSubmit={handleSubmit} autoFocus />
            <ModeSwitcher className="mt-3 justify-center" />
          </div>
        </div>
      )}
    </div>
  );
}
