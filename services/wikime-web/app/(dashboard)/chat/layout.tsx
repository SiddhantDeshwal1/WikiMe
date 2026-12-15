'use client';

import React from 'react';
import { ChatLayoutPresenceProvider } from '@/components/chat/ChatLayoutContext';
import { ChatWorkspace } from '@/components/chat/ChatWorkspace';

export default function ChatLayout({ children }: { children: React.ReactNode }) {
  return (
    <ChatLayoutPresenceProvider>
      <ChatWorkspace />
      {children}
    </ChatLayoutPresenceProvider>
  );
}
