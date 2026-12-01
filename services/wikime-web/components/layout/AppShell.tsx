'use client';

import React, { useState } from 'react';
import { Menu } from 'lucide-react';
import { Toaster } from 'sonner';
import { Sidebar } from '@/components/layout/Sidebar';
import { TopActions } from '@/components/layout/TopActions';
import { HistoryDrawer, SearchModal, LibraryDrawer } from '@/components/panels';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';

interface AppShellProps {
  children: React.ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);

  return (
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-black text-[#EDEDED]">
      {/* Responsive Sidebar: fixed 80px rail on md+ desktop, collapsible drawer on mobile */}
      <Sidebar isMobileOpen={isMobileNavOpen} onMobileClose={() => setIsMobileNavOpen(false)} />

      {/* Main content container */}
      <main className="relative flex flex-col w-full md:ml-[80px] md:w-[calc(100vw-80px)] h-[100dvh] overflow-hidden bg-[#000000]">
        {/* Mobile Header Bar (< md) */}
        <header className="md:hidden flex items-center h-[68px] px-4 border-b border-[#1A1A1A] bg-[#000000] shrink-0 z-20">
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setIsMobileNavOpen(true)}
              aria-label="Open navigation menu"
              aria-expanded={isMobileNavOpen}
              className="p-2 -ml-1 rounded-lg text-[#EDEDED] hover:bg-[#1A1A1A] transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60"
            >
              <Menu className="w-5 h-5" aria-hidden="true" />
            </button>

            <div className="flex items-center gap-2 select-none">
              <svg
                width="22"
                height="22"
                viewBox="0 0 24 24"
                fill="none"
                stroke="#FFFFFF"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="w-[22px] h-[22px] shrink-0"
                aria-hidden="true"
              >
                <polygon points="12 2 2 7 12 12 22 7 12 2" />
                <polyline points="2 17 12 22 22 17" />
                <polyline points="2 12 12 17 22 12" />
              </svg>
              <span className="hidden min-[380px]:inline text-sm font-semibold tracking-tight text-[#EDEDED]">
                WikiMe
              </span>
            </div>
          </div>
        </header>

        {/* Top Actions: Sparkles Upgrade & Incognito Controls */}
        <TopActions />

        {/* Dynamic page content */}
        <div className="flex-1 w-full min-h-0 relative overflow-y-auto">{children}</div>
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
