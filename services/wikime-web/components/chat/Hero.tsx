'use client';

import React from 'react';

export interface HeroProps {
  className?: string;
}

export function Hero({ className = '' }: HeroProps) {
  return (
    <header className={`w-full max-w-[720px] mx-auto text-center ${className}`}>
      <h1 className="font-sans text-[34px] sm:text-[42px] leading-[1.12] font-light text-[var(--gx-hero)] tracking-[-0.02em]">
        Recall everything you&apos;ve saved
      </h1>
      <p className="mt-3 text-[15px] leading-6 text-[var(--gx-hero-sub)]">
        Ask across your notes, links and transcripts. Every answer cites its source.
      </p>
    </header>
  );
}

export default Hero;
