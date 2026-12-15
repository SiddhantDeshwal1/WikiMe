'use client';

import React, { createContext, useContext } from 'react';

const ChatLayoutPresenceContext = createContext(false);

export function ChatLayoutPresenceProvider({ children }: { children: React.ReactNode }) {
  return (
    <ChatLayoutPresenceContext.Provider value={true}>{children}</ChatLayoutPresenceContext.Provider>
  );
}

export function useHasChatLayout(): boolean {
  return useContext(ChatLayoutPresenceContext);
}
