'use client';

import React, { useEffect, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { usePathname } from 'next/navigation';
import { CircleAlert, CircleCheck, Info, Menu, TriangleAlert, X } from 'lucide-react';
import { Toaster } from 'sonner';
import { useCanvasMotion } from '@/hooks/useCanvasMotion';
import { Sidebar } from '@/components/layout/Sidebar';
import { TopActions } from '@/components/layout/TopActions';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';

const SettingsSidebarShell = dynamic(
  () => import('@/components/settings/SettingsSidebarShell').then((m) => m.SettingsSidebarShell),
  { ssr: false },
);

const HistoryDrawer = dynamic(
  () => import('@/components/panels/HistoryDrawer').then((m) => m.HistoryDrawer),
  { ssr: false },
);

const SearchModal = dynamic(
  () => import('@/components/panels/SearchModal').then((m) => m.SearchModal),
  { ssr: false },
);

const LibraryDrawer = dynamic(
  () => import('@/components/panels/LibraryDrawer').then((m) => m.LibraryDrawer),
  { ssr: false },
);

const QuickCaptureBar = dynamic(
  () => import('@/components/capture/QuickCaptureBar').then((m) => m.QuickCaptureBar),
  { ssr: false },
);

const PrivacyConsentModal = dynamic(
  () => import('@/components/auth/PrivacyConsentModal').then((m) => m.PrivacyConsentModal),
  { ssr: false },
);

interface AppShellProps {
  children: React.ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const pathname = usePathname();
  const isSettingsShell = pathname === '/profile' || Boolean(pathname?.startsWith('/settings'));
  const expanded = useUIStore((state) => state.isSidebarExpanded);
  const isHistoryDrawerOpen = useUIStore((state) => state.isHistoryDrawerOpen);
  const isSearchModalOpen = useUIStore((state) => state.isSearchModalOpen);
  const isLibraryDrawerOpen = useUIStore((state) => state.isLibraryDrawerOpen);
  const isQuickCaptureOpen = useUIStore((state) => state.isQuickCaptureOpen);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const privacyNoticeAcknowledged = useAuthStore((state) => state.privacyNoticeAcknowledged);
  const shouldShowPrivacyConsent = isAuthenticated && !privacyNoticeAcknowledged;

  const [hasOpenedHistory, setHasOpenedHistory] = useState(isHistoryDrawerOpen);
  const [hasOpenedSearch, setHasOpenedSearch] = useState(isSearchModalOpen);
  const [hasOpenedLibrary, setHasOpenedLibrary] = useState(isLibraryDrawerOpen);
  const [hasOpenedQuickCapture, setHasOpenedQuickCapture] = useState(isQuickCaptureOpen);

  if (isHistoryDrawerOpen && !hasOpenedHistory) setHasOpenedHistory(true);
  if (isSearchModalOpen && !hasOpenedSearch) setHasOpenedSearch(true);
  if (isLibraryDrawerOpen && !hasOpenedLibrary) setHasOpenedLibrary(true);
  if (isQuickCaptureOpen && !hasOpenedQuickCapture) setHasOpenedQuickCapture(true);

  const canvasRef = useCanvasMotion(expanded);
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const mobileMenuTriggerRef = useRef<HTMLButtonElement>(null);

  // Restore the persisted sidebar state after mount (store uses skipHydration to avoid SSR mismatch)
  useEffect(() => {
    void useUIStore.persist.rehydrate();
  }, []);

  // Ensure LibraryDrawer mounts and opens when triggered via wikime:open-memory (e.g. from SearchModal).
  useEffect(() => {
    const handleOpenMemory = () => {
      setHasOpenedLibrary(true);
      useUIStore.getState().setLibraryDrawerOpen(true);
    };
    window.addEventListener('wikime:open-memory', handleOpenMemory);
    return () => window.removeEventListener('wikime:open-memory', handleOpenMemory);
  }, []);

  // Fallback Cmd/Ctrl+K listener until SearchModal mounts its own listener (prevents double-toggle).
  useEffect(() => {
    if (hasOpenedSearch) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        useUIStore.getState().toggleSearchModal();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [hasOpenedSearch]);

  // Fallback Cmd/Ctrl+Shift+K listener until QuickCaptureBar mounts its own listener.
  useEffect(() => {
    if (hasOpenedQuickCapture) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        useUIStore.getState().toggleQuickCapture();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [hasOpenedQuickCapture]);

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
    <div className="flex h-[100dvh] w-screen overflow-hidden bg-black text-[var(--gx-text)]">
      {isSettingsShell ? (
        <SettingsSidebarShell>{children}</SettingsSidebarShell>
      ) : (
        <>
          {/* Collapsible rail <-> sidebar on md+, drawer on mobile. Pushes the canvas rather than overlaying it. */}
          <Sidebar isMobileOpen={isMobileNavOpen} onMobileClose={handleMobileClose} />

          {/* Main canvas */}
          <main
            ref={canvasRef}
            className="relative flex flex-1 min-w-0 flex-col h-[100dvh] overflow-hidden bg-black"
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
                  <Menu className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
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
        </>
      )}

      {/* Global Interactive Drawers & Modals (lazily mounted; stay mounted once opened for exit animations) */}
      {hasOpenedHistory && <HistoryDrawer />}
      {hasOpenedSearch && <SearchModal />}
      {hasOpenedLibrary && <LibraryDrawer />}
      {hasOpenedQuickCapture && <QuickCaptureBar />}
      {shouldShowPrivacyConsent && <PrivacyConsentModal />}

      {/* Toast notifications */}
      <Toaster
        position="bottom-right"
        theme="dark"
        expand
        closeButton
        icons={{
          success: (
            <CircleCheck className="size-5 text-success" strokeWidth={2} aria-hidden="true" />
          ),
          info: <Info className="size-5 text-foreground" strokeWidth={2} aria-hidden="true" />,
          warning: (
            <TriangleAlert className="size-5 text-warning" strokeWidth={2} aria-hidden="true" />
          ),
          error: (
            <CircleAlert className="size-5 text-destructive" strokeWidth={2} aria-hidden="true" />
          ),
          close: <X className="size-4" strokeWidth={2} aria-hidden="true" />,
        }}
        toastOptions={{
          unstyled: true,
          classNames: {
            toast:
              'flex w-full max-w-sm items-start gap-3 rounded-2xl border border-foreground bg-black p-4 text-foreground shadow-sm relative transition-all duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            success: '!border-success',
            info: '!border-foreground',
            warning: '!border-warning',
            error: '!border-destructive',
            default: '!border-foreground',
            icon: 'mt-0.5 size-5 shrink-0',
            content: 'flex min-w-0 flex-1 flex-col gap-0.5',
            title: 'text-sm font-semibold text-foreground',
            description: 'text-xs text-muted-foreground',
            closeButton:
              'ml-auto shrink-0 text-muted-foreground hover:text-foreground cursor-pointer bg-transparent border-0 static order-last p-0.5',
          },
        }}
      />
    </div>
  );
}

export default AppShell;
