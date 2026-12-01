'use client';

import React from 'react';
import { useAuthStore } from '@/stores/authStore';

export interface GreetingProps {
  className?: string;
}

export function Greeting({ className = '' }: GreetingProps) {
  const displayName = useAuthStore((state) => state.displayName) || 'Man37';

  return (
    <h1
      className={`text-center select-none ${className}`}
      style={{
        fontFamily:
          'var(--font-mono, "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace)',
        fontSize: 'clamp(28px, 2.5vw, 36px)',
        fontWeight: 500,
        color: '#EDEDED',
        lineHeight: 1.3,
        marginBottom: '52px',
      }}
    >
      Hey, {displayName}. Ready to dive in?
    </h1>
  );
}

export default Greeting;
