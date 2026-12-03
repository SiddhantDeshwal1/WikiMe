'use client';

import React, { useState } from 'react';
import { Menu } from 'lucide-react';
import { Toaster } from 'sonner';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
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
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-[#141415] text-[#EDEDED]">
      {/* Responsive Sidebar: 248px archival sidebar on md+ desktop, collapsible drawer on mobile */}
      <Sidebar isMobileOpen={isMobileNavOpen} onMobileClose={() => setIsMobileNavOpen(false)} />

      {/* Main content container */}
      <main className="relative flex flex-1 min-w-0 flex-col h-[100dvh] overflow-hidden bg-[#141415]">
        {/* Top Bar (56px) across desktop & mobile */}
        <header className="flex items-center justify-between h-14 px-4 sm:px-6 border-b border-[#EDEDED]/[0.08] bg-[#0F0F10] shrink-0 z-20">
          <div className="flex items-center gap-2.5 md:hidden">
            <button
              type="button"
              onClick={() => setIsMobileNavOpen(true)}
              aria-label="Open navigation menu"
              aria-expanded={isMobileNavOpen}
              className="p-2 -ml-1 rounded-lg text-[#A1A1A6] hover:text-[#EDEDED] hover:bg-[#2C2C2F] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 cursor-pointer"
            >
              <Menu className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </button>

            <div className="flex items-center gap-2 select-none">
              <WikiMeMark size={20} className="text-[#EDEDED]" />
              <span className="hidden min-[380px]:inline text-sm font-medium text-[#EDEDED]">
                WikiMe
              </span>
            </div>
          </div>

          <div className="hidden md:block" aria-hidden="true" />

          <TopActions />
        </header>

        {/* Dynamic page content */}
        <div className="flex-1 w-full min-h-0 relative overflow-y-auto">{children}</div>
      </main>

      {/* Global Interactive Drawers & Modals */}
      <HistoryDrawer />
      <SearchModal />
      <LibraryDrawer />
      <QuickCaptureBar />

      {/* Toast notifications */}
      <Toaster position="bottom-right" theme="dark" closeButton />
    </div>
  );
}

export default AppShell;
