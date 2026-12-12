'use client';

import React from 'react';
import { PageTransition } from '@/components/motion/PageTransition';

export default function AuthTemplate({ children }: { children: React.ReactNode }) {
  return (
    <PageTransition className="w-full flex flex-col items-center justify-center">
      {children}
    </PageTransition>
  );
}
