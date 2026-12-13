'use client';

import React from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  ArrowDownUp,
  CircleUserRound,
  CreditCard,
  KeyRound,
  Search,
  ShieldCheck,
  Undo2,
  X,
  type LucideIcon,
} from 'lucide-react';
import { UserAvatar } from '@/components/layout/UserAvatar';
import {
  AnimatedSidebar,
  AnimatedSidebarClose,
  AnimatedSidebarContent,
  AnimatedSidebarFooter,
  AnimatedSidebarHeader,
  AnimatedSidebarInset,
  AnimatedSidebarMenu,
  AnimatedSidebarMenuButton,
  AnimatedSidebarMenuItem,
  AnimatedSidebarProvider,
  AnimatedSidebarTrigger,
} from '@/components/ui/animated-sidebar';
import { useAuthStore } from '@/stores/authStore';

interface SettingsNavItem {
  id: 'profile' | 'account' | 'privacy' | 'subscription' | 'data';
  label: string;
  href: string;
  icon: LucideIcon;
  keywords: readonly string[];
  matches: (pathname: string) => boolean;
}

const SETTINGS_NAV_ITEMS: readonly SettingsNavItem[] = [
  {
    id: 'profile',
    label: 'Profile',
    href: '/settings/profile',
    icon: CircleUserRound,
    keywords: ['profile', 'heatmap', 'usage', 'tokens', 'limits', '5-hour', 'weekly'],
    matches: (pathname) => pathname === '/settings/profile' || pathname === '/profile',
  },
  {
    id: 'account',
    label: 'Accounts',
    href: '/settings/account',
    icon: KeyRound,
    keywords: [
      'accounts',
      'account',
      'oauth',
      'google',
      'github',
      'password',
      'email',
      'connected',
    ],
    matches: (pathname) => pathname === '/settings/account' || pathname === '/settings',
  },
  {
    id: 'privacy',
    label: 'Privacy',
    href: '/settings/privacy',
    icon: ShieldCheck,
    keywords: ['privacy', 'testing', 'temporary chat', 'incognito', 'data sharing'],
    matches: (pathname) => pathname === '/settings/privacy',
  },
  {
    id: 'subscription',
    label: 'Manage subscriptions',
    href: '/settings/subscription',
    icon: CreditCard,
    keywords: ['subscription', 'subscriptions', 'billing', 'plans', 'invoices', 'tier'],
    matches: (pathname) => pathname === '/settings/subscription',
  },
  {
    id: 'data',
    label: 'Export / import data',
    href: '/settings/data',
    icon: ArrowDownUp,
    keywords: ['export', 'import', 'data', 'json', 'upload', 'backup'],
    matches: (pathname) => pathname === '/settings/data',
  },
] as const;

function SettingsSidebarInner({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || '/settings';
  const [query, setQuery] = React.useState('');
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);

  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';
  const secondaryLabel = displayName?.trim() && email?.trim() ? email.trim() : null;
  const activeItem = SETTINGS_NAV_ITEMS.find((item) => item.matches(pathname));
  const activeTitle = activeItem?.label ?? 'Settings';

  const normalizedQuery = query.trim().toLowerCase();
  const filteredNavItems = React.useMemo(() => {
    if (!normalizedQuery) return SETTINGS_NAV_ITEMS;
    return SETTINGS_NAV_ITEMS.filter(
      (item) =>
        item.label.toLowerCase().includes(normalizedQuery) ||
        item.keywords.some((kw) => kw.toLowerCase().includes(normalizedQuery)),
    );
  }, [normalizedQuery]);

  return (
    <>
      <AnimatedSidebar ariaLabel="Settings navigation" collapsible="none">
        <AnimatedSidebarHeader>
          <div className="flex items-center justify-between gap-2">
            <Link
              href="/chat"
              prefetch={true}
              aria-label="Back to app"
              className="inline-flex items-center gap-2.5 rounded-lg border-0 bg-transparent p-1 text-sm font-medium text-[var(--text-secondary)] hover:bg-transparent hover:text-[var(--text-primary)] transition-colors duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
            >
              <Undo2
                className="h-5 w-5 shrink-0"
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              />
              <span className="truncate">Back to app</span>
            </Link>
            <AnimatedSidebarClose className="md:hidden ml-auto" />
          </div>

          <div className="relative">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-muted)]"
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            />
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              aria-label="Search settings"
              placeholder="Search settings"
              className="h-9 w-full rounded-xl border border-[var(--border)] bg-[#000000] pl-8 pr-8 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] [&::-webkit-search-cancel-button]:hidden"
            />
            {query.length > 0 ? (
              <button
                type="button"
                onClick={() => setQuery('')}
                aria-label="Clear search"
                className="absolute right-2 top-1/2 -translate-y-1/2 inline-flex h-5 w-5 items-center justify-center rounded-md text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              >
                <X className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
              </button>
            ) : null}
          </div>
        </AnimatedSidebarHeader>

        <AnimatedSidebarContent>
          <nav aria-label="Settings sections">
            {filteredNavItems.length > 0 ? (
              <AnimatedSidebarMenu>
                {filteredNavItems.map((item) => {
                  const Icon = item.icon;
                  const active = item.matches(pathname);
                  return (
                    <AnimatedSidebarMenuItem key={item.id}>
                      <AnimatedSidebarMenuButton
                        href={item.href}
                        isActive={active}
                        tooltip={item.label}
                        icon={
                          <Icon
                            className="h-5 w-5"
                            strokeWidth={2.35}
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            aria-hidden="true"
                          />
                        }
                      >
                        {item.label}
                      </AnimatedSidebarMenuButton>
                    </AnimatedSidebarMenuItem>
                  );
                })}
              </AnimatedSidebarMenu>
            ) : (
              <p className="px-2.5 py-3 text-xs text-[var(--text-muted)]">No matching sections</p>
            )}
          </nav>
        </AnimatedSidebarContent>

        <AnimatedSidebarFooter>
          <div className="flex items-center gap-2.5 min-w-0">
            <UserAvatar circle />
            <div className="min-w-0 flex-1">
              <p className="text-xs font-medium text-[var(--text-primary)] truncate">
                {primaryLabel}
              </p>
              {secondaryLabel ? (
                <p className="text-[11px] text-[var(--text-muted)] truncate">{secondaryLabel}</p>
              ) : null}
            </div>
          </div>
        </AnimatedSidebarFooter>
      </AnimatedSidebar>

      <AnimatedSidebarInset className="bg-[#000000]">
        <header className="flex h-12 shrink-0 items-center gap-2.5 border-b border-[var(--border)] bg-[#000000] px-4 sm:px-6">
          <AnimatedSidebarTrigger className="md:hidden" />
          <span className="text-sm font-medium text-[var(--text-primary)] truncate">
            {activeTitle}
          </span>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
      </AnimatedSidebarInset>
    </>
  );
}

/**
 * Settings workspace shell with BeUI AnimatedSidebar and strictly 5 settings navigation routes.
 */
export function SettingsSidebarShell({ children }: { children: React.ReactNode }) {
  return (
    <AnimatedSidebarProvider className="min-h-full font-sans">
      <SettingsSidebarInner>{children}</SettingsSidebarInner>
    </AnimatedSidebarProvider>
  );
}

export default SettingsSidebarShell;
