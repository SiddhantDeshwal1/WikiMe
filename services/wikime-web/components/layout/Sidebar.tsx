'use client';

import React from 'react';
import { useRouter, usePathname } from 'next/navigation';
import {
  SquarePen,
  Search,
  MessageSquare,
  Library,
  AlertCircle,
  GitMerge,
} from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { UserAvatar } from './UserAvatar';

interface SidebarProps {
  failedScrapesCount?: number;
  conflictsCount?: number;
}

export function Sidebar({ failedScrapesCount = 3, conflictsCount = 0 }: SidebarProps) {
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

  const handleLogoClick = () => {
    resetChat();
    closeAllDrawers();
    if (pathname !== '/' && pathname !== '/chat') {
      router.push('/');
    }
  };

  const handleNewChat = () => {
    resetChat();
    closeAllDrawers();
    if (pathname !== '/' && pathname !== '/chat') {
      router.push('/');
    }
  };

  const handleSearchClick = () => {
    setSearchModalOpen(true);
  };

  const handleHistoryClick = () => {
    toggleHistoryDrawer();
  };

  const handleLibraryClick = () => {
    toggleLibraryDrawer();
  };

  const handleTriageClick = () => {
    closeAllDrawers();
    router.push('/triage');
  };

  const handleConflictsClick = () => {
    closeAllDrawers();
    router.push('/conflicts');
  };

  return (
    <aside
      aria-label="Navigation sidebar"
      className="fixed top-0 left-0 w-[80px] h-screen bg-[#000000] border-r border-[#1A1A1A] flex flex-col items-center z-40 select-none"
      style={{
        paddingTop: '24px',
        paddingBottom: '20px',
      }}
    >
      {/* 1. Application Logo */}
      <button
        type="button"
        onClick={handleLogoClick}
        className="w-[28px] h-[28px] flex items-center justify-center p-0 bg-transparent border-0 cursor-pointer text-white hover:opacity-80 transition-opacity focus:outline-none"
        aria-label="WikiMe Home - Reset chat"
        title="WikiMe Second Brain"
      >
        <svg
          width="28"
          height="28"
          viewBox="0 0 24 24"
          fill="none"
          stroke="#FFFFFF"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="w-[28px] h-[28px]"
          aria-hidden="true"
        >
          {/* Futuristic geometric second-brain outline */}
          <polygon points="12 2 2 7 12 12 22 7 12 2" />
          <polyline points="2 17 12 22 22 17" />
          <polyline points="2 12 12 17 22 12" />
        </svg>
      </button>

      {/* 2. New Chat Button (~45px below the logo) */}
      <div style={{ marginTop: '45px' }}>
        <button
          type="button"
          onClick={handleNewChat}
          className="w-[52px] h-[52px] rounded-[14px] bg-[#1B1B1B] border border-[#242424] flex items-center justify-center text-[#EDEDED] hover:bg-[#252525] transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-600"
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
          className="w-[44px] h-[44px] rounded-[10px] flex items-center justify-center text-[#EDEDED] hover:bg-[#1A1A1A] transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-700 relative group"
          aria-label="Search"
          title="Search (Cmd+K)"
        >
          <Search size={24} color="#EDEDED" strokeWidth={1.8} aria-hidden="true" />
        </button>

        {/* Conversations / History */}
        <button
          type="button"
          onClick={handleHistoryClick}
          className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-700 relative group ${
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
          className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-700 relative group ${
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
          className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-700 relative group ${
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
              pathname === '/triage' ? 'text-[#EDEDED]' : 'text-[#A6A6A6] group-hover:text-[#EDEDED]'
            }`}
            strokeWidth={1.8}
            aria-hidden="true"
          />
          {/* Mock notification badge for failed scrapes */}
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
          className={`w-[44px] h-[44px] rounded-[10px] flex items-center justify-center transition-colors duration-150 cursor-pointer focus:outline-none focus:ring-1 focus:ring-neutral-700 relative group ${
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
              pathname === '/conflicts' ? 'text-[#EDEDED]' : 'text-[#A6A6A6] group-hover:text-[#EDEDED]'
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

      {/* 4. Bottom Section (margin-top: auto, mb: ~18px) */}
      <div className="mt-auto flex flex-col items-center" style={{ marginBottom: '18px' }}>
        <UserAvatar />
      </div>
    </aside>
  );
}

export default Sidebar;
