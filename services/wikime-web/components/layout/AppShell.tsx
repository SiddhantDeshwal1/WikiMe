'use client';

import React from 'react';
import { Toaster } from 'sonner';
import { Sidebar } from '@/components/layout/Sidebar';
import { TopActions } from '@/components/layout/TopActions';
import { HistoryDrawer, SearchModal, LibraryDrawer } from '@/components/panels';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';

interface AppShellProps {
  children: React.ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  return (
    <div className="flex h-screen w-screen overflow-hidden bg-black text-[#EDEDED]">
      {/* Sidebar fixed left (80px width) */}
      <Sidebar />

      {/* Main content container */}
      <main className="relative ml-[80px] w-[calc(100vw-80px)] h-[100dvh] overflow-hidden bg-[#000000]">
        {/* Top Actions: Sparkles Upgrade & Incognito Controls */}
        <TopActions />

        {/* Dynamic page content */}
        <div className="w-full h-full relative">
          {children}
        </div>
      </main>

      {/* Global Interactive Drawers & Modals */}
      <HistoryDrawer />
      <SearchModal />
      <LibraryDrawer />
      <QuickCaptureBar />

      {/* Toast notifications */}
      <Toaster position="bottom-right" theme="dark" closeButton richColors />
    </div>
  );
}

export default AppShell;
