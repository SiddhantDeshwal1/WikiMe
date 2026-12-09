'use client';

import React from 'react';
import { useUIStore } from '@/stores/uiStore';

export interface HeroProps {
  className?: string;
}

export function Hero({ className = '' }: HeroProps) {
  const setLibraryDrawerOpen = useUIStore((s) => s.setLibraryDrawerOpen);

  return (
    <header className={`w-full max-w-[720px] mx-auto text-center ${className}`}>
      <h1 className="font-sans text-[34px] sm:text-[42px] leading-[1.12] font-light text-[var(--gx-hero)] tracking-[-0.02em]">
        Recall everything you&apos;ve saved
      </h1>
      <p className="mt-3 text-[15px] leading-6 text-[var(--gx-hero-sub)]">
        Ask across your notes, links and transcripts. Every answer cites its source.
      </p>
      <button
        type="button"
        onClick={() => setLibraryDrawerOpen(true)}
        className="mt-6 h-9 px-5 rounded-full bg-[var(--gx-pill)] text-[14px] font-medium text-[var(--gx-text)] cursor-pointer hover:brightness-125 transition-[filter] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
      >
        Explore
      </button>
    </header>
  );
}

export default Hero;
