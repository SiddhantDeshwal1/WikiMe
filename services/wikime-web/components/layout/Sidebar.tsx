'use client';

import React, { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { SquarePen, Search, MessageSquare, Library, AlertCircle, GitMerge, X } from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { useAuthStore } from '@/stores/authStore';
import { cn } from '@/lib/utils';
import { UserAvatar } from './UserAvatar';

interface SidebarProps {
  failedScrapesCount?: number;
  conflictsCount?: number;
  isMobileOpen?: boolean;
  onMobileClose?: () => void;
}

export function Sidebar({
  failedScrapesCount = 3,
  conflictsCount = 0,
  isMobileOpen = false,
  onMobileClose,
}: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();

  // Zustand stores
  const setSearchModalOpen = useUIStore((s) => s.setSearchModalOpen);
  const toggleHistoryDrawer = useUIStore((s) => s.toggleHistoryDrawer);
  const toggleLibraryDrawer = useUIStore((s) => s.toggleLibraryDrawer);
  const closeAllDrawers = useUIStore((s) => s.closeAllDrawers);
  const isHistoryDrawerOpen = useUIStore((s) => s.isHistoryDrawerOpen);
  const isLibraryDrawerOpen = useUIStore((s) => s.isLibraryDrawerOpen);

  const resetChat = useChatStore((s) => s.resetChat);
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

  // Close mobile drawer on Escape
  useEffect(() => {
    if (!isMobileOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onMobileClose?.();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isMobileOpen, onMobileClose]);

  const handleLogoClick = () => {
    resetChat();
    closeAllDrawers();
    onMobileClose?.();
    if (pathname !== '/chat') {
      router.push('/chat');
    }
  };

  const handleNewChat = () => {
    resetChat();
    closeAllDrawers();
    onMobileClose?.();
    if (pathname !== '/chat') {
      router.push('/chat');
    }
  };

  const handleSearchClick = () => {
    onMobileClose?.();
    setSearchModalOpen(true);
  };

  const handleHistoryClick = () => {
    onMobileClose?.();
    toggleHistoryDrawer();
  };

  const handleLibraryClick = () => {
    onMobileClose?.();
    toggleLibraryDrawer();
  };

  const handleTriageClick = () => {
    closeAllDrawers();
    onMobileClose?.();
    router.push('/triage');
  };

  const handleConflictsClick = () => {
    closeAllDrawers();
    onMobileClose?.();
    router.push('/conflicts');
  };

  const navRowBase =
    'group w-full h-9 px-3 rounded-lg flex items-center justify-between text-sm border-l-2 transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none cursor-pointer text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

  const getNavRowClasses = (isActive: boolean) =>
    cn(
      navRowBase,
      isActive
        ? 'bg-[var(--bg-raised)] text-[var(--text-primary)] font-medium border-[var(--accent)]'
        : 'border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
    );

  const getIconClasses = (isActive: boolean) =>
    cn(
      'w-4 h-4 shrink-0 transition-[color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none',
      isActive
        ? 'text-[var(--text-primary)]'
        : 'text-[var(--text-muted)] group-hover:text-[var(--text-secondary)]',
    );

  const renderSidebarBody = (isMobile: boolean) => (
    <>
      {/* Top Brand Row */}
      <div className="h-14 px-4 flex items-center justify-between border-b border-[var(--border-hairline)] shrink-0">
        <button
          type="button"
          onClick={handleLogoClick}
          className="flex items-center gap-2 rounded-md px-1 py-1 -ml-1 text-[var(--text-primary)] hover:opacity-85 transition-[opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          aria-label="WikiMe Home - Reset chat"
          title="Return to WikiMe chat"
        >
          <WikiMeMark size={20} className="text-[var(--text-primary)]" />
          <span className="text-base font-medium text-[var(--text-primary)]">WikiMe</span>
        </button>

        {isMobile && (
          <button
            type="button"
            onClick={() => onMobileClose?.()}
            aria-label="Close navigation menu"
            className="p-2 -mr-2 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-[color,background-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] cursor-pointer"
          >
            <X className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          </button>
        )}
      </div>

      {/* Navigation Body */}
      <div className="flex-1 overflow-y-auto px-3 py-4 flex flex-col">
        {/* Primary New Chat Action */}
        <button
          type="button"
          onClick={handleNewChat}
          className="w-full h-9 px-3 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)] flex items-center gap-2 text-sm font-medium text-[var(--text-primary)] transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <SquarePen
            className="w-4 h-4 shrink-0 text-[var(--text-secondary)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
          <span>New chat</span>
        </button>

        {/* Workspace Section */}
        <nav aria-label={isMobile ? 'Mobile primary navigation' : 'Primary navigation'}>
          <p className="mt-6 mb-2 px-3 text-xs font-medium text-[var(--text-muted)]">Workspace</p>
          <div className="flex flex-col gap-1">
            <button
              type="button"
              onClick={handleSearchClick}
              className={getNavRowClasses(false)}
              aria-label="Search"
            >
              <span className="flex items-center gap-2 min-w-0">
                <Search className={getIconClasses(false)} strokeWidth={1.5} aria-hidden="true" />
                <span className="truncate">Search</span>
              </span>
              <kbd className="px-2 py-1 rounded bg-[var(--bg-card)] border border-[var(--border-hairline)] font-mono text-xs leading-none text-[var(--text-muted)] shrink-0">
                ⌘K
              </kbd>
            </button>

            <button
              type="button"
              onClick={handleHistoryClick}
              className={getNavRowClasses(isHistoryDrawerOpen)}
              aria-label="Chat history"
            >
              <span className="flex items-center gap-2 min-w-0">
                <MessageSquare
                  className={getIconClasses(isHistoryDrawerOpen)}
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Chat history</span>
              </span>
            </button>

            <button
              type="button"
              onClick={handleLibraryClick}
              className={getNavRowClasses(isLibraryDrawerOpen)}
              aria-label="Library"
            >
              <span className="flex items-center gap-2 min-w-0">
                <Library
                  className={getIconClasses(isLibraryDrawerOpen)}
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Library</span>
              </span>
            </button>
          </div>

          {/* Maintenance Section */}
          <p className="mt-6 mb-2 px-3 text-xs font-medium text-[var(--text-muted)]">Maintenance</p>
          <div className="flex flex-col gap-1">
            <button
              type="button"
              onClick={handleTriageClick}
              className={getNavRowClasses(pathname === '/triage')}
              aria-label="Dead reports triage"
            >
              <span className="flex items-center gap-2 min-w-0">
                <AlertCircle
                  className={getIconClasses(pathname === '/triage')}
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Dead reports triage</span>
              </span>
              {failedScrapesCount > 0 && (
                <span className="font-mono text-xs tabular-nums text-[var(--text-muted)] shrink-0">
                  {failedScrapesCount}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={handleConflictsClick}
              className={getNavRowClasses(pathname === '/conflicts')}
              aria-label="Conflicts"
            >
              <span className="flex items-center gap-2 min-w-0">
                <GitMerge
                  className={getIconClasses(pathname === '/conflicts')}
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Conflicts</span>
              </span>
              {conflictsCount > 0 && (
                <span className="font-mono text-xs tabular-nums text-[var(--semantic-negative-text)] shrink-0">
                  {conflictsCount}
                </span>
              )}
            </button>
          </div>
        </nav>
      </div>

      {/* Footer with UserAvatar */}
      <div className="px-3 py-3 border-t border-[var(--border-hairline)] flex items-center gap-3 shrink-0">
        <UserAvatar />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-medium text-[var(--text-primary)] truncate">{primaryLabel}</p>
          <p className="text-xs text-[var(--text-muted)] truncate">{workspaceName}</p>
        </div>
      </div>
    </>
  );

  return (
    <>
      {/* Desktop Archival 240px Sidebar (md+ viewports) */}
      <aside
        aria-label="Navigation sidebar"
        className="hidden md:flex w-60 shrink-0 h-full bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex-col select-none z-30"
      >
        {renderSidebarBody(false)}
      </aside>

      {/* Mobile Collapsible Drawer (< md viewports) */}
      {isMobileOpen && (
        <div className="md:hidden fixed inset-0 z-50 flex">
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-[var(--bg-page)]/80 backdrop-blur-[2px] animate-in fade-in duration-150 motion-reduce:animate-none"
            onClick={() => onMobileClose?.()}
            aria-hidden="true"
          />

          {/* Drawer Panel */}
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Mobile navigation drawer"
            className="relative z-10 w-60 max-w-[84vw] h-full bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col select-none animate-in slide-in-from-left duration-150 motion-reduce:animate-none"
          >
            {renderSidebarBody(true)}
          </aside>
        </div>
      )}
    </>
  );
}

export default Sidebar;
