'use client';

import React, { useEffect, useRef, useState } from 'react';
import { Menu } from 'lucide-react';
import { Toaster } from 'sonner';
import { useCanvasMotion } from '@/hooks/useCanvasMotion';
import { Sidebar } from '@/components/layout/Sidebar';
import { TopActions } from '@/components/layout/TopActions';
import { HistoryDrawer, SearchModal, LibraryDrawer } from '@/components/panels';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';
import { useUIStore } from '@/stores/uiStore';

interface AppShellProps {
  children: React.ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const expanded = useUIStore((state) => state.isSidebarExpanded);
  const canvasRef = useCanvasMotion(expanded);
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const mobileMenuTriggerRef = useRef<HTMLButtonElement>(null);

  // Restore the persisted sidebar state after mount (store uses skipHydration to avoid SSR mismatch)
  useEffect(() => {
    void useUIStore.persist.rehydrate();
  }, []);

  useEffect(() => {
    const desktop = matchMedia('(min-width: 768px)');
    const closeOnDesktop = () => {
      if (desktop.matches) setIsMobileNavOpen(false);
    };
    desktop.addEventListener('change', closeOnDesktop);
    return () => desktop.removeEventListener('change', closeOnDesktop);
  }, []);

  const handleMobileClose = () => {
    setIsMobileNavOpen(false);
    requestAnimationFrame(() => {
      mobileMenuTriggerRef.current?.focus();
    });
  };

  return (
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-[var(--gx-canvas)] text-[var(--gx-text)]">
      {/* Collapsible rail <-> sidebar on md+, drawer on mobile. Pushes the canvas rather than overlaying it. */}
      <Sidebar isMobileOpen={isMobileNavOpen} onMobileClose={handleMobileClose} />

      {/* Main canvas */}
      <main
        ref={canvasRef}
        className="relative flex flex-1 min-w-0 flex-col h-[100dvh] overflow-hidden bg-[var(--gx-canvas)]"
      >
        {/* Non-overlapping transparent utility bar */}
        <header className="relative z-20 flex h-14 shrink-0 items-center justify-between px-4 md:px-5 pointer-events-none">
          <div className="md:hidden pointer-events-auto">
            <button
              ref={mobileMenuTriggerRef}
              type="button"
              onClick={() => setIsMobileNavOpen(true)}
              aria-label="Open navigation menu"
              aria-expanded={isMobileNavOpen}
              aria-controls="mobile-nav-drawer"
              className="w-9 h-9 rounded-full flex items-center justify-center text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] cursor-pointer"
            >
              <Menu className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
            </button>
          </div>
          <div className="hidden md:block" aria-hidden="true" />
          <div className="pointer-events-auto">
            <TopActions />
          </div>
        </header>

        {/* Dynamic page content */}
        <div className="relative flex-1 w-full min-h-0 overflow-y-auto">{children}</div>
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
