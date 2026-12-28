'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Filter,
  GitMerge,
  History,
  MessagesSquare,
  PanelLeftClose,
  X,
  type LucideIcon,
} from 'lucide-react';
import { toast } from 'sonner';
import { Collapse } from '@/components/motion/Collapse';
import { MotionDialog } from '@/components/motion/MotionDialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Gauge, getUsageLimitColor, resolveTokenLimitWindows } from '@/components/ui/gauge';
import { useTokenUsageSummary } from '@/hooks/useTokenUsageSummary';
import { deleteConversation, listConflicts, listConversations } from '@/lib/apiClient';
import { switchToConversation } from '@/lib/chatStreamManager';
import type { ConversationDTO } from '@/lib/dtos';
import { matchesConversationId, toChatRouteId } from '@/lib/ingestDisplay';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';
import { SidebarChatRow } from './SidebarChatRow';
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

const SIDEBAR_EXPANDED_WIDTH = 462;
const SIDEBAR_COLLAPSED_WIDTH = 64;

export function Sidebar({ conflictsCount, isMobileOpen = false, onMobileClose }: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();

  const toggleHistoryDrawer = useUIStore((s) => s.toggleHistoryDrawer);
  const closeAllDrawers = useUIStore((s) => s.closeAllDrawers);
  const isHistoryDrawerOpen = useUIStore((s) => s.isHistoryDrawerOpen);
  const isSidebarExpanded = useUIStore((s) => s.isSidebarExpanded);
  const toggleSidebar = useUIStore((s) => s.toggleSidebar);
  const pinnedConversationIds = useUIStore((s) => s.pinnedConversationIds);
  const lockedConversationIds = useUIStore((s) => s.lockedConversationIds);
  const conversationTitleOverrides = useUIStore((s) => s.conversationTitleOverrides);
  const togglePinConversation = useUIStore((s) => s.togglePinConversation);
  const toggleLockConversation = useUIStore((s) => s.toggleLockConversation);
  const setConversationTitleOverride = useUIStore((s) => s.setConversationTitleOverride);
  const clearConversationLocalMeta = useUIStore((s) => s.clearConversationLocalMeta);

  const activeConversationId = useChatStore((s) => s.conversationId);
  const resetChat = useChatStore((s) => s.resetChat);
  const markUploadsCleared = useChatStore((s) => s.markUploadsCleared);

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

  const [isFilterOpen, setIsFilterOpen] = useState(false);
  const [filterText, setFilterText] = useState('');
  const [loadingConversationId, setLoadingConversationId] = useState<string | null>(null);
  const [isNavScrolling, setIsNavScrolling] = useState(false);
  const scrollIdleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const handleNavScroll = () => {
    setIsNavScrolling(true);
    if (scrollIdleTimerRef.current) clearTimeout(scrollIdleTimerRef.current);
    scrollIdleTimerRef.current = setTimeout(() => setIsNavScrolling(false), 700);
  };

  useEffect(
    () => () => {
      if (scrollIdleTimerRef.current) clearTimeout(scrollIdleTimerRef.current);
    },
    [],
  );

  const filterInputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (isFilterOpen) filterInputRef.current?.focus();
  }, [isFilterOpen]);

  const mobileCloseBtnRef = useRef<HTMLButtonElement>(null);

  // Eagerly prefetch primary routes for instant client-side navigation
  useEffect(() => {
    router.prefetch?.('/chat');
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

  const { data: tokenUsageData } = useTokenUsageSummary();
  const { fiveHour, weekly } = useMemo(
    () => resolveTokenLimitWindows(tokenUsageData),
    [tokenUsageData],
  );
  const fiveHourColor = getUsageLimitColor(fiveHour.percentRemaining);
  const weeklyColor = getUsageLimitColor(weekly.percentRemaining);
  const weeklyUsedPercent = Math.round(weekly.percentUsed);

  const conversations = useMemo(() => conversationsQuery.data ?? [], [conversationsQuery.data]);

  const liveConflictsCount = useMemo(() => {
    const items = conflictsQuery.data ?? [];
    return items.filter((c) => !c.resolution_status || c.resolution_status === 'PENDING').length;
  }, [conflictsQuery.data]);

  const effectiveConflictsCount = conflictsCount ?? liveConflictsCount ?? 0;

  const filteredHistory = useMemo(() => {
    const pinnedSet = new Set(pinnedConversationIds);
    const needle = filterText.trim().toLowerCase();
    const withTitles = conversations.map((item) => ({
      item,
      displayTitle: conversationTitleOverrides[item.id] ?? item.title,
      isPinned: pinnedSet.has(item.id),
    }));
    const matching = needle
      ? withTitles.filter((entry) => entry.displayTitle.toLowerCase().includes(needle))
      : withTitles;
    // Keep pinned chats at the top while preserving server recency order within each group.
    return [
      ...matching.filter((entry) => entry.isPinned),
      ...matching.filter((entry) => !entry.isPinned),
    ];
  }, [conversationTitleOverrides, conversations, filterText, pinnedConversationIds]);

  const deleteMutation = useMutation({
    mutationFn: (conversationId: string) => deleteConversation(conversationId),
    onSuccess: (_res, conversationId) => {
      clearConversationLocalMeta(conversationId);
      if (matchesConversationId(activeConversationId, conversationId)) {
        resetChat();
        if (pathname?.startsWith('/chat/')) {
          router.push('/chat');
        }
      }
      toast.success('Conversation deleted');
      void queryClient.invalidateQueries({ queryKey: ['conversations'] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : 'Unable to delete conversation.');
    },
  });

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
    const unassociatedIds = Object.values(useIngestStore.getState().drafts)
      .filter((d) => !d.conversation_id)
      .map((d) => d.ingest_id);
    markUploadsCleared(unassociatedIds);
    resetChat();
    closeAllDrawers();
    onMobileClose?.();
  };

  const handleHistoryClick = () => {
    onMobileClose?.();
    toggleHistoryDrawer();
  };

  const getConversationUrl = (item: ConversationDTO) => {
    const itemChatId = item.chat_id ?? toChatRouteId(item.id);
    const origin = typeof window !== 'undefined' ? window.location.origin : '';
    return `${origin}/chat/${itemChatId}`;
  };

  const handleCopyConversationLink = async (item: ConversationDTO) => {
    const url = getConversationUrl(item);
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url);
        toast.success('Link copied to clipboard');
      } else {
        toast.error('Clipboard is unavailable in this browser.');
      }
    } catch {
      toast.error('Unable to copy link.');
    }
  };

  const handleShareConversation = async (item: ConversationDTO, displayTitle: string) => {
    const url = getConversationUrl(item);
    if (typeof navigator !== 'undefined' && typeof navigator.share === 'function') {
      try {
        await navigator.share({ title: displayTitle, url });
        return;
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
      }
    }
    await handleCopyConversationLink(item);
  };

  const handleSelectSession = async (item: ConversationDTO) => {
    setLoadingConversationId(item.id);
    try {
      await switchToConversation(item.id, {
        mode: 'switch',
        fallbackChatId: item.chat_id ?? toChatRouteId(item.id),
        onSuccess: (_detail, targetChatId) => {
          navigateTo(`/chat/${targetChatId}`);
        },
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to load conversation.');
    } finally {
      setLoadingConversationId((prev) => (prev === item.id ? null : prev));
    }
  };

  const isOverlayOpen = isHistoryDrawerOpen;
  const isNewChatActive = pathname === '/chat' && !isOverlayOpen && activeConversationId === null;

  const primaryNavItems: NavItemConfig[] = [
    {
      id: 'new-chat',
      label: 'New chat',
      icon: MessagesSquare,
      href: '/chat',
      onClick: handleNewChatClick,
      isActive: isNewChatActive,
      ariaCurrent: isNewChatActive ? 'page' : undefined,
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
    'w-10 h-10 rounded-full flex items-center justify-center shrink-0 cursor-pointer text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none',
    focusRing,
  );

  const navRow = (isActive: boolean) =>
    cn(
      'group w-full h-10 px-3 rounded-xl flex items-center justify-between text-[14px] cursor-pointer text-left transition-[color,background-color] duration-150 motion-reduce:transition-none',
      focusRing,
      isActive
        ? 'bg-[var(--gx-active-row)] text-[var(--gx-text)]'
        : 'text-[var(--gx-text-nav)] hover:bg-[var(--gx-active-row)]/70',
    );

  const navIcon = 'w-[22px] h-[22px] shrink-0 text-[var(--gx-text-muted)]';

  const renderHeader = (expanded: boolean, isMobile: boolean) =>
    expanded ? (
      <div className="h-14 px-3 pl-4 flex items-center justify-between shrink-0">
        <Link
          href="/chat"
          prefetch
          onClick={handleNewChatClick}
          className={cn(
            'flex items-center rounded-md px-1 py-1 -ml-1 text-[var(--gx-text)] cursor-pointer',
            focusRing,
          )}
          aria-label="WikiMe Home - Reset chat"
          title="Return to WikiMe chat"
        >
          <span className="font-sans not-italic text-[26px] leading-none font-semibold tracking-[-0.03em] whitespace-nowrap">
            WikiMe
          </span>
        </Link>

        <div className="flex items-center gap-0.5">
          {isMobile ? (
            <button
              ref={mobileCloseBtnRef}
              type="button"
              onClick={() => onMobileClose?.()}
              aria-label="Close navigation menu"
              className={iconButton}
            >
              <X
                className="w-[22px] h-[22px]"
                strokeWidth={2.4}
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              />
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
              <PanelLeftClose
                className="w-[22px] h-[22px]"
                strokeWidth={2.4}
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              />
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
          <span className="font-sans not-italic text-[26px] leading-none font-semibold tracking-[-0.03em]">
            W
          </span>
        </Link>
      </div>
    );

  const renderNav = (expanded: boolean) =>
    expanded ? (
      <nav
        aria-label="Primary"
        className="sidebar-scroll-area flex-1 min-h-0 overflow-y-auto px-3 pt-3 pb-4"
        data-scrolling={isNavScrolling}
        onScroll={handleNavScroll}
      >
        <div className="flex flex-col gap-0.5">
          {primaryNavItems
            .filter((item) => !item.railOnly)
            .map((item) => {
              const Icon = item.icon;
              const content = (
                <>
                  <span className="flex items-center gap-3 min-w-0">
                    <Icon
                      className={navIcon}
                      strokeWidth={2.4}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      aria-hidden="true"
                    />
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

        <div className="mt-5 mb-1 pl-3 pr-1 flex items-center justify-between">
          <p className="text-xs font-medium text-[var(--gx-text-meta)]">History</p>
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
              'w-8 h-8 rounded-full flex items-center justify-center cursor-pointer hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none',
              focusRing,
              isFilterOpen
                ? 'text-[var(--gx-text)] bg-[var(--gx-pill)]'
                : 'text-[var(--gx-text-muted)] hover:text-[var(--gx-text)]',
            )}
          >
            <Filter
              className="w-5 h-5"
              strokeWidth={2.4}
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            />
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
                <X
                  className="w-4 h-4"
                  strokeWidth={2.4}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                />
              </button>
            )}
          </div>
        </Collapse>
        <ul className="flex flex-col gap-0.5">
          {filteredHistory.map(({ item, displayTitle, isPinned }) => {
            const itemChatId = item.chat_id ?? toChatRouteId(item.id);
            const isSelected =
              matchesConversationId(activeConversationId, item.id) ||
              pathname === `/chat/${itemChatId}`;
            const isLocked = lockedConversationIds.includes(item.id);
            return (
              <SidebarChatRow
                key={item.id}
                id={item.id}
                title={displayTitle}
                isSelected={isSelected}
                isLoading={loadingConversationId === item.id}
                isPinned={isPinned}
                isLocked={isLocked}
                isDeleting={deleteMutation.isPending && deleteMutation.variables === item.id}
                onSelect={() => void handleSelectSession(item)}
                onTogglePin={() => {
                  togglePinConversation(item.id);
                  toast.success(isPinned ? 'Chat unpinned' : 'Chat pinned');
                }}
                onRename={(nextTitle) => {
                  setConversationTitleOverride(item.id, nextTitle);
                  toast.success('Chat renamed');
                }}
                onShare={() => void handleShareConversation(item, displayTitle)}
                onCopyLink={() => void handleCopyConversationLink(item)}
                onToggleLock={() => {
                  toggleLockConversation(item.id);
                  toast.success(isLocked ? 'Chat unlocked' : 'Chat locked');
                }}
                onDelete={() => {
                  if (isLocked) {
                    toast.error('Unlock this chat before deleting it.');
                    return;
                  }
                  deleteMutation.mutate(item.id);
                }}
              />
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
        className="sidebar-scroll-area flex-1 min-h-0 flex flex-col items-center gap-3 pt-5 overflow-y-auto"
        data-scrolling={isNavScrolling}
        onScroll={handleNavScroll}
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
              <Icon
                className="w-[22px] h-[22px]"
                strokeWidth={2.4}
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              />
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
              <Icon
                className="w-[22px] h-[22px]"
                strokeWidth={2.4}
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              />
            </button>
          );
        })}
      </nav>
    );

  // Keep Usage Gauge <DropdownMenu> and <UserAvatar /> in the same tree position across collapsed <-> expanded so open dropdowns never unmount.
  const renderFooter = (expanded: boolean) => (
    <div
      className={cn(
        'shrink-0 flex flex-col gap-2 border-t border-[var(--border)]',
        expanded ? 'px-3 py-3' : 'px-2 py-3 items-center',
      )}
    >
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
            }}
            aria-label={`Usage limits, ${weeklyUsedPercent}% used this week`}
            title="Usage limits"
            className={cn(
              'flex items-center rounded-xl cursor-pointer select-none transition-[color,background-color] duration-150 motion-reduce:transition-none hover:bg-[var(--gx-active-row)]/70',
              focusRing,
              expanded ? 'w-full gap-3 px-2 py-1.5 text-left' : 'w-10 h-10 justify-center',
            )}
          >
            <Gauge
              size={32}
              strokeWidth={11}
              value={weeklyUsedPercent}
              primary={weeklyColor}
              secondary="rgba(255,255,255,0.16)"
              showValue
              aria-hidden="true"
            />
            {expanded && (
              <div className="min-w-0 flex-1">
                <p className="text-[13px] font-medium text-[var(--gx-text)] truncate leading-4">
                  Usage limits
                </p>
                <p className="text-xs text-[var(--gx-text-meta)] tabular-nums truncate leading-4">
                  {Math.round(weekly.percentRemaining)}% left
                </p>
              </div>
            )}
          </button>
        </DropdownMenuTrigger>

        <DropdownMenuContent
          side={expanded ? 'top' : 'right'}
          align={expanded ? 'start' : 'end'}
          sideOffset={8}
          className="w-72 rounded-2xl border border-[var(--border-strong)] bg-black p-3 space-y-3"
        >
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium text-[var(--gx-text)]">5-hour limit</span>
              <span className="tabular-nums text-[var(--gx-text-muted)]">
                {Math.round(fiveHour.percentRemaining)}% left
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
              <div
                className="h-full rounded-full transition-[width,background-color] duration-300 motion-reduce:transition-none"
                style={{
                  width: `${Math.max(0, Math.min(100, fiveHour.percentRemaining))}%`,
                  backgroundColor: fiveHourColor,
                }}
              />
            </div>
            <p className="text-[11px] tabular-nums text-[var(--gx-text-meta)]">
              {fiveHour.remaining.toLocaleString()} / {fiveHour.limit.toLocaleString()} tokens left
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-[var(--gx-text)]">Weekly limit</span>
                <span className="tabular-nums text-[var(--gx-text-muted)]">
                  {Math.round(weekly.percentRemaining)}% left
                </span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                <div
                  className="h-full rounded-full transition-[width,background-color] duration-300 motion-reduce:transition-none"
                  style={{
                    width: `${Math.max(0, Math.min(100, weekly.percentRemaining))}%`,
                    backgroundColor: weeklyColor,
                  }}
                />
              </div>
              <p className="text-[11px] tabular-nums text-[var(--gx-text-meta)]">
                {weekly.remaining.toLocaleString()} / {weekly.limit.toLocaleString()} tokens left
              </p>
            </div>
            <Gauge
              size={32}
              strokeWidth={11}
              value={weeklyUsedPercent}
              primary={weeklyColor}
              secondary="rgba(255,255,255,0.16)"
              showValue
              aria-hidden="true"
            />
          </div>

          <DropdownMenuSeparator />

          <DropdownMenuItem asChild>
            <Link href="/profile" prefetch onClick={handleRouteLinkClick}>
              View full usage &amp; heatmap
            </Link>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <div
        className={cn('flex items-center', expanded ? 'w-full gap-3 px-2 py-1' : 'justify-center')}
      >
        <UserAvatar circle side={expanded ? 'top' : 'right'} align={expanded ? 'start' : 'end'} />
        {expanded && (
          <div className="min-w-0 flex-1">
            <p className="text-[14px] text-[var(--gx-text)] truncate leading-5">{primaryLabel}</p>
            <p className="text-xs text-[var(--gx-text-meta)] truncate leading-4">{workspaceName}</p>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop rail <-> sidebar (md+). Smoothly animates width via CSS and pushes the canvas. */}
      <aside
        aria-label="Navigation sidebar"
        data-state={isSidebarExpanded ? 'expanded' : 'collapsed'}
        style={{ width: isSidebarExpanded ? SIDEBAR_EXPANDED_WIDTH : SIDEBAR_COLLAPSED_WIDTH }}
        onClick={(event) => {
          if (isSidebarExpanded) return;
          const target = event.target as HTMLElement | null;
          if (!target || !event.currentTarget.contains(target)) return;
          if (
            target.closest(
              '[data-slot="dropdown-menu-trigger"], [data-slot="dropdown-menu-content"]',
            )
          ) {
            return;
          }
          useUIStore.getState().setSidebarExpanded(true);
        }}
        className={cn(
          'hidden md:flex shrink-0 h-full flex-col select-none z-30 overflow-hidden bg-black border-r border-[var(--border)] transition-[width] duration-[280ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          !isSidebarExpanded && 'cursor-pointer',
        )}
      >
        <div
          className="flex h-full min-h-0 flex-col"
          style={{ width: isSidebarExpanded ? SIDEBAR_EXPANDED_WIDTH : SIDEBAR_COLLAPSED_WIDTH }}
        >
          <div className="flex flex-1 min-h-0 flex-col">
            {renderHeader(isSidebarExpanded, false)}
            {renderNav(isSidebarExpanded)}
          </div>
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
          className="fixed inset-y-0 left-0 z-50 w-[462px] max-w-[84vw] h-full bg-black border-r border-[var(--border)] flex flex-col select-none"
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
