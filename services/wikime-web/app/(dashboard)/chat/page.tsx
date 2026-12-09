'use client';

import React, { useCallback } from 'react';
import { useChatStore } from '@/stores/chatStore';
import { Greeting } from '@/components/chat/Greeting';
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
    <div className="relative flex flex-col h-full w-full overflow-hidden bg-[var(--bg-page)] text-[var(--text-primary)]">
      {isEmptyConversation ? (
        /* Landing View: Archival Context Header + Structured Composer + Quiet Caption */
        <div className="flex-1 min-h-0 w-full overflow-y-auto">
          <div className="pt-24 md:pt-32 pb-12 px-6 w-full">
            <div className="max-w-[760px] mx-auto w-full">
              <Greeting />
              <ChatComposer onSubmit={handleSubmit} autoFocus />
              <p className="mt-3 text-xs text-[var(--text-muted)]">
                Responses cite saved notes and captured links in this session
              </p>
            </div>
          </div>
        </div>
      ) : (
        /* Active Chat View: Scrollable Message Stream + Docked Bottom Composer */
        <div className="relative flex flex-col h-full w-full justify-between overflow-hidden bg-[var(--bg-page)]">
          {/* Scrollable conversational turn list */}
          <div className="flex-1 min-h-0 w-full overflow-y-auto">
            <ChatMessageList />
          </div>

          {/* Bottom docked composer container */}
          <div className="w-full shrink-0 px-4 sm:px-6 pb-4 pt-2 bg-[var(--bg-page)] z-20">
            <ChatComposer onSubmit={handleSubmit} autoFocus />
          </div>
        </div>
      )}
    </div>
  );
}
