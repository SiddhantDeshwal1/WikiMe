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
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-[var(--bg-page)] text-[var(--text-primary)]">
      {/* Responsive Sidebar: 240px archival sidebar on md+ desktop, collapsible drawer on mobile */}
      <Sidebar isMobileOpen={isMobileNavOpen} onMobileClose={() => setIsMobileNavOpen(false)} />

      {/* Main content container */}
      <main className="relative flex flex-1 min-w-0 flex-col h-[100dvh] overflow-hidden bg-[var(--bg-page)]">
        {/* Top Bar: mobile rail header (< md) and seamless utility bar on md+ desktop */}
        <header className="flex items-center justify-between h-14 px-4 md:px-6 border-b border-[var(--border-hairline)] md:border-transparent bg-[var(--bg-rail)] md:bg-[var(--bg-page)] shrink-0 z-20">
          <div className="flex items-center gap-2 md:hidden">
            <button
              type="button"
              onClick={() => setIsMobileNavOpen(true)}
              aria-label="Open navigation menu"
              aria-expanded={isMobileNavOpen}
              className="p-2 -ml-2 rounded-lg text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-[color,background-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] cursor-pointer"
            >
              <Menu className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
            </button>

            <div className="flex items-center gap-2 select-none">
              <WikiMeMark size={20} className="text-[var(--text-primary)]" />
              <span className="hidden min-[380px]:inline text-sm font-medium text-[var(--text-primary)]">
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
      <Toaster
        position="bottom-right"
        theme="dark"
        closeButton
        toastOptions={{
          style: {
            background: 'var(--bg-card)',
            borderColor: 'var(--border-strong)',
            color: 'var(--text-primary)',
            boxShadow: 'none',
          },
        }}
      />
    </div>
  );
}

export default AppShell;
