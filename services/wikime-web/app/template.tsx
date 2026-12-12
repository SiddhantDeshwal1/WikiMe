'use client';

import React from 'react';
import { PageTransition } from '@/components/motion/PageTransition';

export default function RootTemplate({ children }: { children: React.ReactNode }) {
  return <PageTransition className="min-h-[100dvh] w-full">{children}</PageTransition>;
}
