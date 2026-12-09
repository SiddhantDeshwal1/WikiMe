'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import {
  SquarePen,
  Search,
  Library,
  History,
  AlertCircle,
  GitMerge,
  Plus,
  Folder,
  Filter,
  Settings,
  PanelLeftClose,
  PanelLeftOpen,
  X,
  type LucideIcon,
} from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { ConnectedAccountsModal } from '@/components/auth/ConnectedAccountsModal';
import { useUIStore } from '@/stores/uiStore';
import { useChatStore } from '@/stores/chatStore';
import { useAuthStore } from '@/stores/authStore';
import { MOCK_HISTORY_CONVERSATIONS, buildHistorySessionMessages } from '@/lib/mockHistory';
import type { HistoryItem } from '@/lib/mockHistory';
import { cn } from '@/lib/utils';
import { UserAvatar } from './UserAvatar';

interface SidebarProps {
  failedScrapesCount?: number;
  conflictsCount?: number;
  isMobileOpen?: boolean;
  onMobileClose?: () => void;
}

interface NavItemConfig {
  id: string;
  label: string;
  icon: LucideIcon;
  onClick: () => void;
  isActive: boolean;
  ariaCurrent?: 'page';
  ariaPressed?: boolean;
  badgeCount?: number;
  badgeTone?: 'muted' | 'negative';
  railOnly?: boolean;
}

const focusRing =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

export function Sidebar({
  failedScrapesCount = 3,
  conflictsCount = 0,
  isMobileOpen = false,
  onMobileClose,
}: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();

  const setSearchModalOpen = useUIStore((s) => s.setSearchModalOpen);
  const toggleHistoryDrawer = useUIStore((s) => s.toggleHistoryDrawer);
  const toggleLibraryDrawer = useUIStore((s) => s.toggleLibraryDrawer);
  const closeAllDrawers = useUIStore((s) => s.closeAllDrawers);
  const isHistoryDrawerOpen = useUIStore((s) => s.isHistoryDrawerOpen);
  const isLibraryDrawerOpen = useUIStore((s) => s.isLibraryDrawerOpen);
  const isSidebarExpanded = useUIStore((s) => s.isSidebarExpanded);
  const toggleSidebar = useUIStore((s) => s.toggleSidebar);

  const messagesCount = useChatStore((s) => s.messages.length);
  const resetChat = useChatStore((s) => s.resetChat);
  const setMessages = useChatStore((s) => s.setMessages);
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

  const [isFilterOpen, setIsFilterOpen] = useState(false);
  const [filterText, setFilterText] = useState('');
  const [activeHistoryId, setActiveHistoryId] = useState<string | null>(null);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);

  const mobileDrawerRef = useRef<HTMLElement>(null);
  const mobileCloseBtnRef = useRef<HTMLButtonElement>(null);

  const filteredHistory = useMemo(() => {
    const needle = filterText.trim().toLowerCase();
    if (!needle) return MOCK_HISTORY_CONVERSATIONS;
    return MOCK_HISTORY_CONVERSATIONS.filter((item) => item.title.toLowerCase().includes(needle));
  }, [filterText]);

  // Reset transient filter state when sidebar collapses or mobile drawer closes
  useEffect(() => {
    if (!isSidebarExpanded && !isMobileOpen) {
      setIsFilterOpen(false);
      setFilterText('');
    }
  }, [isSidebarExpanded, isMobileOpen]);

  // Clear selected history item when returning to empty chat or leaving /chat
  useEffect(() => {
    if (pathname !== '/chat' || messagesCount === 0) {
      setActiveHistoryId(null);
    }
  }, [pathname, messagesCount]);

  // Focus management, Tab trap, and Escape handling inside the mobile drawer
  useEffect(() => {
    if (!isMobileOpen) return;
    mobileCloseBtnRef.current?.focus();

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (isFilterOpen) {
          setIsFilterOpen(false);
          setFilterText('');
          return;
        }
        onMobileClose?.();
        return;
      }

      if (e.key === 'Tab' && mobileDrawerRef.current) {
        const focusables = Array.from(
          mobileDrawerRef.current.querySelectorAll<HTMLElement>(
            'button:not([disabled]), [href], input:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isMobileOpen, isFilterOpen, onMobileClose]);

  const navigateTo = (target: string) => {
    closeAllDrawers();
    onMobileClose?.();
    if (pathname !== target) {
      router.push(target);
    }
  };

  const goToChat = () => {
    resetChat();
    setActiveHistoryId(null);
    navigateTo('/chat');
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

  const handleSelectSession = (item: HistoryItem) => {
    setActiveHistoryId(item.id);
    setMessages(buildHistorySessionMessages(item));
    navigateTo('/chat');
  };

  const isOverlayOpen = isLibraryDrawerOpen || isHistoryDrawerOpen;
  const isNewChatActive = pathname === '/chat' && !isOverlayOpen && activeHistoryId === null;

  const primaryNavItems: NavItemConfig[] = [
    {
      id: 'new-chat',
      label: 'New chat',
      icon: SquarePen,
      onClick: goToChat,
      isActive: isNewChatActive,
      ariaCurrent: isNewChatActive ? 'page' : undefined,
    },
    {
      id: 'search',
      label: 'Search',
      icon: Search,
      onClick: handleSearchClick,
      isActive: false,
      railOnly: true,
    },
    {
      id: 'library',
      label: 'Library',
      icon: Library,
      onClick: handleLibraryClick,
      isActive: isLibraryDrawerOpen,
      ariaPressed: isLibraryDrawerOpen,
    },
    {
      id: 'history',
      label: 'Chat history',
      icon: History,
      onClick: handleHistoryClick,
      isActive: isHistoryDrawerOpen,
      ariaPressed: isHistoryDrawerOpen,
      railOnly: true,
    },
    {
      id: 'triage',
      label: 'Dead reports triage',
      icon: AlertCircle,
      onClick: () => navigateTo('/triage'),
      isActive: pathname === '/triage' && !isOverlayOpen,
      ariaCurrent: pathname === '/triage' ? 'page' : undefined,
      badgeCount: failedScrapesCount,
      badgeTone: 'muted',
    },
    {
      id: 'conflicts',
      label: 'Conflicts',
      icon: GitMerge,
      onClick: () => navigateTo('/conflicts'),
      isActive: pathname === '/conflicts' && !isOverlayOpen,
      ariaCurrent: pathname === '/conflicts' ? 'page' : undefined,
      badgeCount: conflictsCount,
      badgeTone: 'negative',
    },
  ];

  const iconButton = cn(
    'w-9 h-9 rounded-full flex items-center justify-center shrink-0 cursor-pointer text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none',
    focusRing,
  );

  const navRow = (isActive: boolean) =>
    cn(
      'group w-full h-9 px-3 rounded-xl flex items-center justify-between text-[14px] cursor-pointer text-left transition-[color,background-color] duration-150 motion-reduce:transition-none',
      focusRing,
      isActive
        ? 'bg-[var(--gx-active-row)] text-[var(--gx-text)]'
        : 'text-[var(--gx-text-nav)] hover:bg-[var(--gx-active-row)]/70',
    );

  const navIcon = 'w-[18px] h-[18px] shrink-0 text-[var(--gx-text-muted)]';

  const renderRail = () => (
    <>
      <div className="h-14 pt-4 flex justify-center shrink-0">
        <button
          type="button"
          onClick={goToChat}
          aria-label="WikiMe Home - Reset chat"
          title="WikiMe"
          className={cn('rounded-md text-[var(--gx-text)] cursor-pointer', focusRing)}
        >
          <WikiMeMark size={22} />
        </button>
      </div>

      <nav
        aria-label="Primary"
        className="flex-1 min-h-0 flex flex-col items-center gap-4 pt-6 overflow-y-auto"
      >
        {primaryNavItems.map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.id}
              type="button"
              onClick={item.onClick}
              aria-label={item.label}
              title={item.label}
              aria-current={item.ariaCurrent}
              aria-pressed={item.ariaPressed}
              className={cn(
                iconButton,
                item.isActive && 'bg-[var(--gx-pill)] text-[var(--gx-text)] hover:brightness-125',
              )}
            >
              <Icon className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
            </button>
          );
        })}
        <button
          type="button"
          onClick={toggleSidebar}
          aria-label="Expand sidebar"
          title="Expand sidebar"
          aria-expanded={false}
          className={iconButton}
        >
          <PanelLeftOpen className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
        </button>
      </nav>

      <div className="pb-4 flex flex-col items-center gap-3 shrink-0">
        <button
          type="button"
          onClick={() => setIsSettingsOpen(true)}
          aria-label="Settings"
          title="Settings"
          className={iconButton}
        >
          <Settings className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
        </button>
        <UserAvatar circle />
      </div>
    </>
  );

  const renderFull = (isMobile: boolean) => (
    <>
      <div className="h-14 px-3 pl-4 flex items-center justify-between shrink-0">
        <button
          type="button"
          onClick={goToChat}
          className={cn(
            'flex items-center gap-3 rounded-md px-1 py-1 -ml-1 text-[var(--gx-text)] cursor-pointer',
            focusRing,
          )}
          aria-label="WikiMe Home - Reset chat"
          title="Return to WikiMe chat"
        >
          <WikiMeMark size={22} />
          <span className="text-[18px] font-medium">WikiMe</span>
        </button>

        <div className="flex items-center">
          <button
            type="button"
            onClick={handleSearchClick}
            aria-label="Search"
            title="Search"
            className={iconButton}
          >
            <Search className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
          </button>
          {isMobile ? (
            <button
              ref={mobileCloseBtnRef}
              type="button"
              onClick={() => onMobileClose?.()}
              aria-label="Close navigation menu"
              className={iconButton}
            >
              <X className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              onClick={toggleSidebar}
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
              aria-expanded={true}
              className={iconButton}
            >
              <PanelLeftClose className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      <nav aria-label="Primary" className="flex-1 min-h-0 overflow-y-auto px-3 pt-3 pb-4">
        <div className="flex flex-col gap-0.5">
          {primaryNavItems
            .filter((item) => !item.railOnly)
            .map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={item.onClick}
                  className={navRow(item.isActive)}
                  aria-label={item.label}
                  aria-current={item.ariaCurrent}
                  aria-pressed={item.ariaPressed}
                >
                  <span className="flex items-center gap-3 min-w-0">
                    <Icon className={navIcon} strokeWidth={1.5} aria-hidden="true" />
                    <span className="truncate">{item.label}</span>
                  </span>
                  {item.badgeCount !== undefined && item.badgeCount > 0 && (
                    <span
                      className={cn(
                        'text-xs tabular-nums shrink-0',
                        item.badgeTone === 'negative'
                          ? 'text-[var(--semantic-negative-text)]'
                          : 'text-[var(--gx-text-meta)]',
                      )}
                    >
                      {item.badgeCount}
                    </span>
                  )}
                </button>
              );
            })}
        </div>

        <p className="mt-5 mb-1 px-3 text-xs font-medium text-[var(--gx-text-meta)]">Workspace</p>
        <div className="flex flex-col gap-0.5">
          <button
            type="button"
            disabled
            className={cn(navRow(false), 'opacity-50 cursor-not-allowed')}
            aria-label="New workspace (coming soon)"
            title="Coming soon"
          >
            <span className="flex items-center gap-3 min-w-0">
              <Plus className={navIcon} strokeWidth={1.5} aria-hidden="true" />
              <span className="truncate">New workspace</span>
            </span>
          </button>
          <div className="h-9 px-3 flex items-center gap-3 text-[14px] text-[var(--gx-text-nav)]">
            <Folder className={navIcon} strokeWidth={1.5} aria-hidden="true" />
            <span className="truncate">{workspaceName}</span>
          </div>
        </div>

        <div className="mt-5 mb-1 pl-3 pr-1 flex items-center justify-between">
          <p className="text-xs font-medium text-[var(--gx-text-meta)]">All</p>
          <button
            type="button"
            onClick={() => {
              setIsFilterOpen((open) => !open);
              if (isFilterOpen) setFilterText('');
            }}
            aria-label="Filter conversations"
            aria-pressed={isFilterOpen}
            title="Filter conversations"
            className={cn(
              'w-7 h-7 rounded-full flex items-center justify-center cursor-pointer hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none',
              focusRing,
              isFilterOpen
                ? 'text-[var(--gx-text)] bg-[var(--gx-pill)]'
                : 'text-[var(--gx-text-muted)] hover:text-[var(--gx-text)]',
            )}
          >
            <Filter className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>
        {isFilterOpen && (
          <div className="relative mb-1 mx-1">
            <input
              type="text"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter by title"
              aria-label="Filter conversations by title"
              autoFocus
              className="w-full h-8 pl-3 pr-8 rounded-lg bg-[var(--gx-active-row)] text-[13px] text-[var(--gx-text)] placeholder:text-[var(--gx-text-meta)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
            />
            {filterText.length > 0 && (
              <button
                type="button"
                onClick={() => setFilterText('')}
                aria-label="Clear filter"
                className={cn(
                  'absolute right-1.5 top-1/2 -translate-y-1/2 w-5 h-5 rounded-full flex items-center justify-center text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] cursor-pointer',
                  focusRing,
                )}
              >
                <X className="w-3 h-3" strokeWidth={1.5} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
        <ul className="flex flex-col gap-0.5">
          {filteredHistory.map((item) => {
            const isSelected = activeHistoryId === item.id && pathname === '/chat';
            return (
              <li key={item.id}>
                <button
                  type="button"
                  onClick={() => handleSelectSession(item)}
                  className={cn(navRow(isSelected), 'font-normal')}
                  title={item.title}
                >
                  <span className="truncate">{item.title}</span>
                </button>
              </li>
            );
          })}
          {filteredHistory.length === 0 && (
            <li className="px-3 py-2 text-[13px] text-[var(--gx-text-meta)]">No matches</li>
          )}
        </ul>
      </nav>

      <div className="px-3 py-3 flex items-center gap-3 shrink-0">
        <UserAvatar circle />
        <div className="min-w-0 flex-1">
          <p className="text-[14px] text-[var(--gx-text)] truncate leading-5">{primaryLabel}</p>
          <p className="text-xs text-[var(--gx-text-meta)] truncate leading-4">{workspaceName}</p>
        </div>
        <button
          type="button"
          onClick={() => setIsSettingsOpen(true)}
          aria-label="Settings"
          title="Settings"
          className={iconButton}
        >
          <Settings className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
        </button>
      </div>
    </>
  );

  return (
    <>
      {/* Desktop rail <-> sidebar (md+). Width animates and pushes the canvas. */}
      <aside
        aria-label="Navigation sidebar"
        data-state={isSidebarExpanded ? 'expanded' : 'collapsed'}
        style={{ width: isSidebarExpanded ? 'var(--gx-sidebar-w)' : 'var(--gx-rail-w)' }}
        className={cn(
          'hidden md:flex shrink-0 h-full flex-col select-none z-30 overflow-hidden transition-[width,background-color] duration-[220ms] ease-[var(--ease-out)] motion-reduce:transition-none',
          isSidebarExpanded
            ? 'bg-[var(--gx-sidebar)] border-r border-[var(--gx-border)]/60'
            : 'bg-[var(--gx-canvas)] border-r border-transparent',
        )}
      >
        {isSidebarExpanded ? renderFull(false) : renderRail()}
      </aside>

      {/* Mobile Collapsible Drawer (< md viewports) */}
      {isMobileOpen && (
        <div className="md:hidden fixed inset-0 z-50 flex">
          <div
            className="fixed inset-0 bg-[var(--gx-canvas)]/80 backdrop-blur-[2px]"
            onClick={() => onMobileClose?.()}
            aria-hidden="true"
          />
          <aside
            ref={mobileDrawerRef}
            id="mobile-nav-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Mobile navigation drawer"
            className="relative z-10 w-[272px] max-w-[84vw] h-full bg-[var(--gx-sidebar)] border-r border-[var(--gx-border)]/60 flex flex-col select-none"
          >
            {renderFull(true)}
          </aside>
        </div>
      )}

      <ConnectedAccountsModal open={isSettingsOpen} onOpenChange={setIsSettingsOpen} />
    </>
  );
}

export default Sidebar;
