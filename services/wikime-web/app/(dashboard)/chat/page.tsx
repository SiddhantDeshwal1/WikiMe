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
    <div className="relative flex flex-col h-full w-full overflow-hidden bg-black text-[#EDEDED]">
      {isEmptyConversation ? (
        /* Landing View: Monospaced Greeting + Centered 1140px Pill Composer + Negative Space */
        <div className="flex flex-col items-center justify-start h-full w-full pt-[clamp(72px,20vh,220px)] md:pt-[clamp(180px,34vh,380px)] px-4 sm:px-6 overflow-y-auto">
          <Greeting />
          <ChatComposer onSubmit={handleSubmit} autoFocus />
          <div className="mt-5 inline-flex items-center gap-2 px-3 py-1 rounded-full bg-[#0D0D0D] border border-[#1E1E1E] text-[11px] text-[#7A7A7A] text-center">
            <span
              className="w-1.5 h-1.5 rounded-full bg-[#63A8F8]/80 shrink-0"
              aria-hidden="true"
            />
            <span>MVP Preview · AI chat responses are simulated in this release</span>
          </div>
          {/* Bottom negative space fills remainder naturally */}
        </div>
      ) : (
        /* Active Chat View: Scrollable Message Stream + Docked Bottom Composer */
        <div className="relative flex flex-col h-full w-full justify-between overflow-hidden">
          <div className="px-4 sm:px-6 pt-3 sm:pt-5 shrink-0">
            <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-full bg-[#0D0D0D] border border-[#1E1E1E] text-[11px] text-[#7A7A7A]">
              <span
                className="w-1.5 h-1.5 rounded-full bg-[#63A8F8]/80 shrink-0"
                aria-hidden="true"
              />
              <span>MVP Preview · Simulated AI responses</span>
            </div>
          </div>

          {/* Scrollable conversational turn list */}
          <div className="flex-1 w-full overflow-y-auto">
            <ChatMessageList />
          </div>

          {/* Bottom docked composer container */}
          <div className="w-full shrink-0 px-4 sm:px-6 pb-4 sm:pb-6 pt-2 bg-gradient-to-t from-black via-black/80 to-transparent z-20">
            <ChatComposer onSubmit={handleSubmit} autoFocus />
          </div>
        </div>
      )}
    </div>
  );
}
