'use client';

import React from 'react';
import { useParams } from 'next/navigation';
import { useHasChatLayout } from '@/components/chat/ChatLayoutContext';
import { ChatWorkspace } from '@/components/chat/ChatWorkspace';

export default function ChatDetailPage() {
  const hasChatLayout = useHasChatLayout();
  const params = useParams<{ chatId?: string }>();
  if (hasChatLayout) {
    return null;
  }
  const chatId = typeof params?.chatId === 'string' ? params.chatId : undefined;
  return <ChatWorkspace routeChatId={chatId} />;
}
