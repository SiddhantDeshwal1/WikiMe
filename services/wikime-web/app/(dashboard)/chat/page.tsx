'use client';

import React from 'react';
import { useHasChatLayout } from '@/components/chat/ChatLayoutContext';
import { ChatWorkspace } from '@/components/chat/ChatWorkspace';

export default function ChatPage() {
  const hasChatLayout = useHasChatLayout();
  if (hasChatLayout) {
    return null;
  }
  return <ChatWorkspace />;
}
