'use client';

import React, { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { SquarePen, Search, MessageSquare, Library, AlertCircle, GitMerge, X } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { useAuthStore } from '@/stores/authStore';
import { UserAvatar } from './UserAvatar';

interface SidebarProps {
  failedScrapesCount?: number;
  conflictsCount?: number;
  isMobileOpen?: boolean;
  onMobileClose?: () => void;
}

function BrandLogo() {
  return (
    <svg
      width="28"
      height="28"
      viewBox="0 0 24 24"
      fill="none"
      stroke="#FFFFFF"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      className="w-[28px] h-[28px] shrink-0"
      aria-hidden="true"
    >
      {/* Futuristic geometric second-brain outline */}
      <polygon points="12 2 2 7 12 12 22 7 12 2" />
      <polyline points="2 17 12 22 22 17" />
      <polyline points="2 12 12 17 22 12" />
    </svg>
  );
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
    if (pathname !== '/' && pathname !== '/chat') {
      router.push('/');
    }
  };

  const handleNewChat = () => {
    resetChat();
    closeAllDrawers();
    onMobileClose?.();
    if (pathname !== '/' && pathname !== '/chat') {
      router.push('/');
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

  return (
    <>
      {/* Desktop Fixed 80px Rail (md+ viewports) */}
      <aside
        aria-label="Navigation sidebar"
        className="hidden md:flex fixed top-0 left-0 w-[80px] h-screen bg-[#000000] border-r border-[#1A1A1A] flex-col items-center z-40 select-none"
        style={{
          paddingTop: '24px',
          paddingBottom: '20px',
        }}
      >
        {/* 1. Application Logo */}
        <button
          type="button"
          onClick={handleLogoClick}
          className="w-[28px] h-[28px] flex items-center justify-center p-0 bg-transparent border-0 cursor-pointer text-white hover:opacity-80 transition-opacity focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 rounded"
          aria-label="WikiMe Home - Reset chat"
          title="WikiMe Second Brain"
        >
          <BrandLogo />
        </button>

        {/* 2. New Chat Button (~45px below the logo) */}
        <div style={{ marginTop: '45px' }}>
          <button
            type="button"
            onClick={handleNewChat}
            className="w-[52px] h-[52px] rounded-[14px] bg-[#1B1B1B] border border-[#242424] flex items-center justify-center text-[#EDEDED] hover:bg-[#252525] transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60"
            aria-label="New chat"
            title="New chat"
          >
            <SquarePen size={23} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
          </button>
        </div>

        {/* 3. Navigation Icons (aligned vertically with ~28px gap) */}
        <nav
          aria-label="Primary navigation"
          className="flex flex-col items-center"
          style={{ marginTop: '28px', gap: '28px' }}
        >
          {/* Search */}
          <button
            type="button"
            onClick={handleSearchClick}
            className="w-[44px] h-[44px] rounded-[10px] flex items-center justify-center text-[#EDEDED] hover:bg-[#1A1A1A] transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 relative group"
            aria-label="Search"
            title="Search (Cmd+K)"
          >
            <Search size={24} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
          </button>

          {/* Conversations / History */}
          <button
            type="button"
            onClick={handleHistoryClick}
            className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 relative group ${
              isHistoryDrawerOpen ? 'bg-[#1A1A1A] text-white' : 'text-[#EDEDED] hover:bg-[#1A1A1A]'
            }`}
            aria-label="Chat history"
            title="Chat History"
          >
            <MessageSquare size={24} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
          </button>

          {/* Library */}
          <button
            type="button"
            onClick={handleLibraryClick}
            className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 relative group ${
              isLibraryDrawerOpen ? 'bg-[#1A1A1A] text-white' : 'text-[#EDEDED] hover:bg-[#1A1A1A]'
            }`}
            aria-label="Library"
            title="Library"
          >
            <Library size={24} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
          </button>

          {/* Triage / Dead Reports */}
          <button
            type="button"
            onClick={handleTriageClick}
            className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 relative group ${
              pathname === '/triage'
                ? 'bg-[#1A1A1A] text-[#EDEDED]'
                : 'text-[#A6A6A6] hover:text-[#EDEDED] hover:bg-[#1A1A1A]'
            }`}
            aria-label="Dead reports triage"
            title="Dead reports triage"
          >
            <AlertCircle
              size={23}
              className={`transition-colors duration-150 ${
                pathname === '/triage'
                  ? 'text-[#EDEDED]'
                  : 'text-[#A6A6A6] group-hover:text-[#EDEDED]'
              }`}
              strokeWidth={1.8}
              aria-hidden="true"
            />
            {failedScrapesCount > 0 && (
              <span
                className="absolute top-[8px] right-[8px] w-[7px] h-[7px] rounded-full bg-amber-500 ring-2 ring-[#000000]"
                aria-hidden="true"
              />
            )}
          </button>

          {/* Conflicts */}
          <button
            type="button"
            onClick={handleConflictsClick}
            className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 relative group ${
              pathname === '/conflicts'
                ? 'bg-[#1A1A1A] text-[#EDEDED]'
                : 'text-[#A6A6A6] hover:text-[#EDEDED] hover:bg-[#1A1A1A]'
            }`}
            aria-label="Conflicts"
            title="Conflicts"
          >
            <GitMerge
              size={23}
              className={`transition-colors duration-150 ${
                pathname === '/conflicts'
                  ? 'text-[#EDEDED]'
                  : 'text-[#A6A6A6] group-hover:text-[#EDEDED]'
              }`}
              strokeWidth={1.8}
              aria-hidden="true"
            />
            {conflictsCount > 0 && (
              <span
                className="absolute top-[8px] right-[8px] w-[7px] h-[7px] rounded-full bg-rose-500 ring-2 ring-[#000000]"
                aria-hidden="true"
              />
            )}
          </button>
        </nav>

        {/* 4. Bottom Section */}
        <div className="mt-auto flex flex-col items-center" style={{ marginBottom: '18px' }}>
          <UserAvatar />
        </div>
      </aside>

      {/* Mobile Collapsible Drawer (< md viewports) */}
      {isMobileOpen && (
        <div className="md:hidden fixed inset-0 z-50 flex">
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-black/75 backdrop-blur-[2px] animate-in fade-in duration-150"
            onClick={() => onMobileClose?.()}
            aria-hidden="true"
          />

          {/* Drawer Panel */}
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Mobile navigation drawer"
            className="relative z-10 w-[264px] max-w-[82vw] h-full bg-[#000000] border-r border-[#1A1A1A] flex flex-col p-5 select-none shadow-2xl animate-in slide-in-from-left duration-200"
          >
            {/* Drawer Header */}
            <div className="flex items-center justify-between pb-5 border-b border-[#1A1A1A]">
              <button
                type="button"
                onClick={handleLogoClick}
                className="flex items-center gap-2.5 text-white hover:opacity-85 transition-opacity focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 rounded"
                aria-label="WikiMe Home - Reset chat"
              >
                <BrandLogo />
                <span className="text-sm font-semibold tracking-tight text-[#EDEDED]">WikiMe</span>
              </button>

              <button
                type="button"
                onClick={() => onMobileClose?.()}
                aria-label="Close navigation menu"
                className="p-2 rounded-lg text-[#A6A6A6] hover:text-[#EDEDED] hover:bg-[#1A1A1A] transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>

            {/* New Chat CTA */}
            <button
              type="button"
              onClick={handleNewChat}
              className="mt-5 w-full h-11 px-3.5 rounded-[12px] bg-[#1B1B1B] border border-[#242424] flex items-center gap-3 text-sm font-medium text-[#EDEDED] hover:bg-[#252525] transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60"
            >
              <SquarePen size={18} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
              <span>New chat</span>
            </button>

            {/* Mobile Nav Links */}
            <nav aria-label="Mobile primary navigation" className="mt-5 flex flex-col gap-1.5">
              <button
                type="button"
                onClick={handleSearchClick}
                className="w-full px-3 py-2.5 rounded-[10px] flex items-center gap-3 text-sm text-[#EDEDED] hover:bg-[#1A1A1A] transition-colors cursor-pointer text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60"
              >
                <Search size={19} strokeWidth={1.8} aria-hidden="true" />
                <span>Search</span>
              </button>

              <button
                type="button"
                onClick={handleHistoryClick}
                className={`w-full px-3 py-2.5 rounded-[10px] flex items-center gap-3 text-sm transition-colors cursor-pointer text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 ${
                  isHistoryDrawerOpen
                    ? 'bg-[#1A1A1A] text-white'
                    : 'text-[#EDEDED] hover:bg-[#1A1A1A]'
                }`}
              >
                <MessageSquare size={19} strokeWidth={1.8} aria-hidden="true" />
                <span>Chat history</span>
              </button>

              <button
                type="button"
                onClick={handleLibraryClick}
                className={`w-full px-3 py-2.5 rounded-[10px] flex items-center gap-3 text-sm transition-colors cursor-pointer text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 ${
                  isLibraryDrawerOpen
                    ? 'bg-[#1A1A1A] text-white'
                    : 'text-[#EDEDED] hover:bg-[#1A1A1A]'
                }`}
              >
                <Library size={19} strokeWidth={1.8} aria-hidden="true" />
                <span>Library</span>
              </button>

              <button
                type="button"
                onClick={handleTriageClick}
                className={`w-full px-3 py-2.5 rounded-[10px] flex items-center justify-between text-sm transition-colors cursor-pointer text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 ${
                  pathname === '/triage'
                    ? 'bg-[#1A1A1A] text-[#EDEDED]'
                    : 'text-[#B4B4B4] hover:text-[#EDEDED] hover:bg-[#1A1A1A]'
                }`}
              >
                <span className="flex items-center gap-3">
                  <AlertCircle size={19} strokeWidth={1.8} aria-hidden="true" />
                  <span>Dead reports triage</span>
                </span>
                {failedScrapesCount > 0 && (
                  <span className="w-2 h-2 rounded-full bg-amber-500" aria-hidden="true" />
                )}
              </button>

              <button
                type="button"
                onClick={handleConflictsClick}
                className={`w-full px-3 py-2.5 rounded-[10px] flex items-center justify-between text-sm transition-colors cursor-pointer text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60 ${
                  pathname === '/conflicts'
                    ? 'bg-[#1A1A1A] text-[#EDEDED]'
                    : 'text-[#B4B4B4] hover:text-[#EDEDED] hover:bg-[#1A1A1A]'
                }`}
              >
                <span className="flex items-center gap-3">
                  <GitMerge size={19} strokeWidth={1.8} aria-hidden="true" />
                  <span>Conflicts</span>
                </span>
                {conflictsCount > 0 && (
                  <span className="w-2 h-2 rounded-full bg-rose-500" aria-hidden="true" />
                )}
              </button>
            </nav>

            {/* Drawer Footer with UserAvatar */}
            <div className="mt-auto pt-4 border-t border-[#1A1A1A] flex items-center gap-3">
              <UserAvatar />
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium text-[#EDEDED] truncate">
                  {displayName?.trim() || email?.trim() || 'WikiMe User'}
                </p>
                <p className="text-[11px] text-[#888888] truncate">Workspace: {workspaceName}</p>
              </div>
            </div>
          </aside>
        </div>
      )}
    </>
  );
}

export default Sidebar;
