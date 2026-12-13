'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import {
  AlertCircle,
  Filter,
  Folder,
  GitMerge,
  History,
  Library,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  SquarePen,
  X,
  type LucideIcon,
} from 'lucide-react';
import { toast } from 'sonner';
import { Collapse } from '@/components/motion/Collapse';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import {
  getConversation,
  listConflicts,
  listConversations,
  listDeadReports,
} from '@/lib/apiClient';
import type { ConversationDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';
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
  href?: string;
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
  failedScrapesCount,
  conflictsCount,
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

  const activeConversationId = useChatStore((s) => s.conversationId);
  const resetChat = useChatStore((s) => s.resetChat);
  const setConversationId = useChatStore((s) => s.setConversationId);
  const setMessages = useChatStore((s) => s.setMessages);
  const clearStreamBuffer = useChatStore((s) => s.clearStreamBuffer);
  const setStreaming = useChatStore((s) => s.setStreaming);

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

  const [isFilterOpen, setIsFilterOpen] = useState(false);
  const [filterText, setFilterText] = useState('');
  const [loadingConversationId, setLoadingConversationId] = useState<string | null>(null);

  const filterInputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (isFilterOpen) filterInputRef.current?.focus();
  }, [isFilterOpen]);

  const mobileCloseBtnRef = useRef<HTMLButtonElement>(null);

  // Eagerly prefetch primary routes for instant client-side navigation
  useEffect(() => {
    router.prefetch?.('/chat');
    router.prefetch?.('/triage');
    router.prefetch?.('/conflicts');
  }, [router]);

  const conversationsQuery = useQuery({
    queryKey: ['conversations', workspaceId],
    queryFn: ({ signal }) => listConversations(signal),
    enabled: isAuthenticated,
  });

  const conflictsQuery = useQuery({
    queryKey: ['conflicts', workspaceId],
    queryFn: ({ signal }) => listConflicts(signal),
    enabled: isAuthenticated,
  });

  const deadReportsQuery = useQuery({
    queryKey: ['dead-reports', workspaceId],
    queryFn: ({ signal }) => listDeadReports(signal),
    enabled: isAuthenticated,
  });

  const conversations = useMemo(() => conversationsQuery.data ?? [], [conversationsQuery.data]);

  const liveConflictsCount = useMemo(() => {
    const items = conflictsQuery.data ?? [];
    return items.filter((c) => !c.resolution_status || c.resolution_status === 'PENDING').length;
  }, [conflictsQuery.data]);

  const liveFailedScrapesCount = deadReportsQuery.data?.length ?? 0;

  const effectiveConflictsCount = conflictsCount ?? liveConflictsCount ?? 0;
  const effectiveFailedScrapesCount = failedScrapesCount ?? liveFailedScrapesCount ?? 0;

  const filteredHistory = useMemo(() => {
    const needle = filterText.trim().toLowerCase();
    if (!needle) return conversations;
    return conversations.filter((item) => item.title.toLowerCase().includes(needle));
  }, [conversations, filterText]);

  // Reset transient filter state when sidebar collapses or mobile drawer closes
  useEffect(() => {
    if (!isSidebarExpanded && !isMobileOpen) {
      setIsFilterOpen(false);
      setFilterText('');
    }
  }, [isSidebarExpanded, isMobileOpen]);

  const navigateTo = (target: string) => {
    closeAllDrawers();
    onMobileClose?.();
    if (pathname !== target) {
      router.push(target);
    }
  };

  const handleRouteLinkClick = () => {
    closeAllDrawers();
    onMobileClose?.();
  };

  const handleNewChatClick = () => {
    resetChat();
    closeAllDrawers();
    onMobileClose?.();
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

  const handleSelectSession = async (item: ConversationDTO) => {
    if (loadingConversationId) return;
    setLoadingConversationId(item.id);
    try {
      const detail = await getConversation(item.id);
      setStreaming(false);
      clearStreamBuffer();
      setConversationId(detail.id);
      setMessages(Array.isArray(detail.messages) ? detail.messages : []);
      navigateTo('/chat');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to load conversation.');
    } finally {
      setLoadingConversationId(null);
    }
  };

  const isOverlayOpen = isLibraryDrawerOpen || isHistoryDrawerOpen;
  const isNewChatActive = pathname === '/chat' && !isOverlayOpen && activeConversationId === null;

  const primaryNavItems: NavItemConfig[] = [
    {
      id: 'new-chat',
      label: 'New chat',
      icon: SquarePen,
      href: '/chat',
      onClick: handleNewChatClick,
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
      href: '/triage',
      onClick: handleRouteLinkClick,
      isActive: pathname === '/triage' && !isOverlayOpen,
      ariaCurrent: pathname === '/triage' ? 'page' : undefined,
      badgeCount: effectiveFailedScrapesCount,
      badgeTone: 'muted',
    },
    {
      id: 'conflicts',
      label: 'Conflicts',
      icon: GitMerge,
      href: '/conflicts',
      onClick: handleRouteLinkClick,
      isActive: pathname === '/conflicts' && !isOverlayOpen,
      ariaCurrent: pathname === '/conflicts' ? 'page' : undefined,
      badgeCount: effectiveConflictsCount,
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

  const renderHeader = (expanded: boolean, isMobile: boolean) =>
    expanded ? (
      <div className="h-14 px-3 pl-4 flex items-center justify-between shrink-0">
        <Link
          href="/chat"
          prefetch
          onClick={handleNewChatClick}
          className={cn(
            'flex items-center gap-3 rounded-md px-1 py-1 -ml-1 text-[var(--gx-text)] cursor-pointer',
            focusRing,
          )}
          aria-label="WikiMe Home - Reset chat"
          title="Return to WikiMe chat"
        >
          <WikiMeMark size={22} />
          <span className="text-[18px] font-medium">WikiMe</span>
        </Link>

        <div className="flex items-center">
          <button
            type="button"
            onClick={handleSearchClick}
            aria-label="Search"
            title="Search"
            className={iconButton}
          >
            <Search className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
          </button>
          {isMobile ? (
            <button
              ref={mobileCloseBtnRef}
              type="button"
              onClick={() => onMobileClose?.()}
              aria-label="Close navigation menu"
              className={iconButton}
            >
              <X className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation();
                toggleSidebar();
              }}
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
              aria-expanded={true}
              className={iconButton}
            >
              <PanelLeftClose className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
    ) : (
      <div className="h-14 pt-4 flex justify-center shrink-0">
        <Link
          href="/chat"
          prefetch
          onClick={handleNewChatClick}
          aria-label="WikiMe Home - Reset chat"
          title="WikiMe"
          className={cn('rounded-md text-[var(--gx-text)] cursor-pointer', focusRing)}
        >
          <WikiMeMark size={22} />
        </Link>
      </div>
    );

  const renderNav = (expanded: boolean) =>
    expanded ? (
      <nav aria-label="Primary" className="flex-1 min-h-0 overflow-y-auto px-3 pt-3 pb-4">
        <div className="flex flex-col gap-0.5">
          {primaryNavItems
            .filter((item) => !item.railOnly)
            .map((item) => {
              const Icon = item.icon;
              const content = (
                <>
                  <span className="flex items-center gap-3 min-w-0">
                    <Icon className={navIcon} strokeWidth={2} aria-hidden="true" />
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
                </>
              );

              return item.href ? (
                <Link
                  key={item.id}
                  href={item.href}
                  prefetch
                  onClick={item.onClick}
                  className={navRow(item.isActive)}
                  aria-label={item.label}
                  aria-current={item.ariaCurrent}
                >
                  {content}
                </Link>
              ) : (
                <button
                  key={item.id}
                  type="button"
                  onClick={item.onClick}
                  className={navRow(item.isActive)}
                  aria-label={item.label}
                  aria-current={item.ariaCurrent}
                  aria-pressed={item.ariaPressed}
                >
                  {content}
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
              <Plus className={navIcon} strokeWidth={2} aria-hidden="true" />
              <span className="truncate">New workspace</span>
            </span>
          </button>
          <div className="h-9 px-3 flex items-center gap-3 text-[14px] text-[var(--gx-text-nav)]">
            <Folder className={navIcon} strokeWidth={2} aria-hidden="true" />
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
            <Filter className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
        <Collapse open={isFilterOpen}>
          <div className="relative mb-1 mx-1">
            <input
              type="text"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter by title"
              aria-label="Filter conversations by title"
              ref={filterInputRef}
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
                <X className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
              </button>
            )}
          </div>
        </Collapse>
        <ul className="flex flex-col gap-0.5">
          {filteredHistory.map((item) => {
            const isSelected = activeConversationId === item.id && pathname === '/chat';
            return (
              <li key={item.id}>
                <button
                  type="button"
                  disabled={loadingConversationId !== null}
                  onClick={() => void handleSelectSession(item)}
                  className={cn(navRow(isSelected), 'font-normal disabled:opacity-60')}
                  title={item.title}
                >
                  <span className="truncate">{item.title}</span>
                </button>
              </li>
            );
          })}
          {filteredHistory.length === 0 && (
            <li className="px-3 py-2 text-[13px] text-[var(--gx-text-meta)]">
              {conversationsQuery.isLoading
                ? 'Loading conversations...'
                : filterText.trim()
                  ? 'No matches'
                  : 'No conversations yet.'}
            </li>
          )}
        </ul>
      </nav>
    ) : (
      <nav
        aria-label="Primary"
        className="flex-1 min-h-0 flex flex-col items-center gap-4 pt-6 overflow-y-auto"
      >
        {primaryNavItems.map((item) => {
          const Icon = item.icon;
          const classes = cn(
            iconButton,
            item.isActive && 'bg-[var(--gx-pill)] text-[var(--gx-text)] hover:brightness-125',
          );

          return item.href ? (
            <Link
              key={item.id}
              href={item.href}
              prefetch
              onClick={item.onClick}
              aria-label={item.label}
              title={item.label}
              aria-current={item.ariaCurrent}
              className={classes}
            >
              <Icon className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
            </Link>
          ) : (
            <button
              key={item.id}
              type="button"
              onClick={item.onClick}
              aria-label={item.label}
              title={item.label}
              aria-current={item.ariaCurrent}
              aria-pressed={item.ariaPressed}
              className={classes}
            >
              <Icon className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
            </button>
          );
        })}
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            useUIStore.getState().setSidebarExpanded(true);
          }}
          aria-label="Expand sidebar"
          title="Expand sidebar"
          aria-expanded={false}
          className={iconButton}
        >
          <PanelLeftOpen className="w-[18px] h-[18px]" strokeWidth={2} aria-hidden="true" />
        </button>
      </nav>
    );

  // Keep <UserAvatar /> in the same tree position across collapsed <-> expanded so open dropdowns never unmount.
  const renderFooter = (expanded: boolean) => (
    <div
      className={cn(
        'shrink-0 flex items-center',
        expanded ? 'px-3 py-3 gap-3' : 'pb-4 justify-center',
      )}
    >
      <UserAvatar circle />
      {expanded && (
        <div className="min-w-0 flex-1">
          <p className="text-[14px] text-[var(--gx-text)] truncate leading-5">{primaryLabel}</p>
          <p className="text-xs text-[var(--gx-text-meta)] truncate leading-4">{workspaceName}</p>
        </div>
      )}
    </div>
  );

  return (
    <>
      {/* Desktop rail <-> sidebar (md+). Width animates and pushes the canvas. */}
      <aside
        aria-label="Navigation sidebar"
        data-state={isSidebarExpanded ? 'expanded' : 'collapsed'}
        onClick={(event) => {
          if (!isSidebarExpanded && event.currentTarget.contains(event.target as Node)) {
            useUIStore.getState().setSidebarExpanded(true);
          }
        }}
        style={{ width: isSidebarExpanded ? 'var(--gx-sidebar-w)' : 'var(--gx-rail-w)' }}
        className={cn(
          'hidden md:flex shrink-0 h-full flex-col select-none z-30 overflow-hidden transition-[background-color] duration-[220ms] ease-[var(--ease-out)] motion-reduce:transition-none',
          isSidebarExpanded
            ? 'bg-[var(--gx-sidebar)] border-r border-[var(--gx-border)]/60'
            : 'bg-[var(--gx-canvas)] border-r border-transparent cursor-pointer',
        )}
      >
        <div
          className="wm-sidebar-content flex h-full min-h-0 flex-col"
          style={{ width: isSidebarExpanded ? 272 : 64 }}
        >
          {renderHeader(isSidebarExpanded, false)}
          {renderNav(isSidebarExpanded)}
          {renderFooter(isSidebarExpanded)}
        </div>
      </aside>

      {/* Mobile Collapsible Drawer (< md viewports) */}
      <MotionDialog
        open={isMobileOpen}
        onOpenChange={(open) => {
          if (!open) onMobileClose?.();
        }}
        title="Mobile navigation drawer"
        side
      >
        <aside
          id="mobile-nav-drawer"
          role="dialog"
          aria-modal="true"
          aria-label="Mobile navigation drawer"
          className="fixed inset-y-0 left-0 z-50 w-[272px] max-w-[84vw] h-full bg-[var(--gx-sidebar)] border-r border-[var(--gx-border)]/60 flex flex-col select-none"
        >
          {renderHeader(true, true)}
          {renderNav(true)}
          {renderFooter(true)}
        </aside>
      </MotionDialog>
    </>
  );
}

export default Sidebar;
