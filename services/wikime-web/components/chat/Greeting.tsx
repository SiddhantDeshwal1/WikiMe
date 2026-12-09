'use client';

import React from 'react';
import { useAuthStore } from '@/stores/authStore';

export interface GreetingProps {
  className?: string;
}

export function Greeting({ className = '' }: GreetingProps) {
  const workspaceName = useAuthStore((state) => state.workspaceName);

  return (
    <header className={`w-full max-w-[760px] mx-auto mb-6 ${className}`}>
      <p className="text-xs font-mono text-[var(--text-muted)] tabular-nums mb-2">
        {workspaceName || 'Personal'} index
      </p>
      <h1 className="font-sans text-[28px] sm:text-[32px] leading-[1.15] font-medium text-[var(--text-primary)] tracking-[-0.015em]">
        Recall from your saved memory
      </h1>
      <p className="text-sm leading-5 text-[var(--text-secondary)] mt-2">
        Search notes, transcripts, and captured links with source citations
      </p>
    </header>
  );
}

export default Greeting;
