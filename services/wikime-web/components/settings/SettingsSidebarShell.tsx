'use client';

import React from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  ArrowDownUp,
  ArrowLeft,
  CircleUserRound,
  CreditCard,
  KeyRound,
  PanelLeft,
  ShieldCheck,
  type LucideIcon,
} from 'lucide-react';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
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
  AnimatedSidebarRail,
  AnimatedSidebarTrigger,
  useAnimatedSidebar,
} from '@/components/ui/animated-sidebar';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';

interface SettingsNavItem {
  id: 'profile' | 'account' | 'privacy' | 'subscription' | 'data';
  label: string;
  href: string;
  icon: LucideIcon;
  matches: (pathname: string) => boolean;
}

const SETTINGS_NAV_ITEMS: readonly SettingsNavItem[] = [
  {
    id: 'profile',
    label: 'Profile',
    href: '/settings/profile',
    icon: CircleUserRound,
    matches: (pathname) => pathname === '/settings/profile' || pathname === '/profile',
  },
  {
    id: 'account',
    label: 'Accounts',
    href: '/settings/account',
    icon: KeyRound,
    matches: (pathname) => pathname === '/settings/account' || pathname === '/settings',
  },
  {
    id: 'privacy',
    label: 'Privacy',
    href: '/settings/privacy',
    icon: ShieldCheck,
    matches: (pathname) => pathname === '/settings/privacy',
  },
  {
    id: 'subscription',
    label: 'Manage subscriptions',
    href: '/settings/subscription',
    icon: CreditCard,
    matches: (pathname) => pathname === '/settings/subscription',
  },
  {
    id: 'data',
    label: 'Export / import data',
    href: '/settings/data',
    icon: ArrowDownUp,
    matches: (pathname) => pathname === '/settings/data',
  },
] as const;

function SettingsSidebarInner({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || '/settings';
  const { open, isMobile } = useAnimatedSidebar();
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);

  const isCollapsed = !isMobile && !open;
  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';
  const secondaryLabel = displayName?.trim() && email?.trim() ? email.trim() : null;
  const activeItem = SETTINGS_NAV_ITEMS.find((item) => item.matches(pathname));
  const activeTitle = activeItem?.label ?? 'Settings';

  return (
    <>
      <AnimatedSidebar ariaLabel="Settings navigation" collapsible="icon">
        <AnimatedSidebarHeader>
          <div
            className={cn(
              'flex items-center',
              isCollapsed ? 'justify-center' : 'justify-between gap-2',
            )}
          >
            <div className={cn('flex items-center gap-2 min-w-0', isCollapsed && 'justify-center')}>
              <WikiMeMark size={18} className="text-[var(--text-primary)]" />
              {!isCollapsed ? (
                <span className="text-sm font-semibold tracking-tight text-[var(--text-primary)] truncate">
                  Settings
                </span>
              ) : null}
            </div>
            <div className="flex items-center gap-1">
              <AnimatedSidebarClose />
              {!isCollapsed ? <AnimatedSidebarTrigger className="hidden md:inline-flex" /> : null}
            </div>
          </div>

          <Link
            href="/chat"
            prefetch={true}
            aria-label="Back to chat"
            title={isCollapsed ? 'Back to chat' : undefined}
            className={cn(
              'inline-flex items-center rounded-lg border border-[var(--border)] bg-[var(--muted)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:border-[var(--border-strong)] transition-[color,border-color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              isCollapsed ? 'justify-center px-2' : 'gap-1.5',
            )}
          >
            <ArrowLeft className="h-3.5 w-3.5 shrink-0" strokeWidth={2} aria-hidden="true" />
            {!isCollapsed ? <span className="truncate">Back to chat</span> : null}
          </Link>
        </AnimatedSidebarHeader>

        <AnimatedSidebarContent>
          <nav aria-label="Settings sections">
            <AnimatedSidebarMenu>
              {SETTINGS_NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active = item.matches(pathname);
                return (
                  <AnimatedSidebarMenuItem key={item.id}>
                    <AnimatedSidebarMenuButton
                      href={item.href}
                      isActive={active}
                      tooltip={item.label}
                      icon={<Icon className="h-4 w-4" strokeWidth={2} aria-hidden="true" />}
                    >
                      {item.label}
                    </AnimatedSidebarMenuButton>
                  </AnimatedSidebarMenuItem>
                );
              })}
            </AnimatedSidebarMenu>
          </nav>
        </AnimatedSidebarContent>

        <AnimatedSidebarFooter>
          <div
            className={cn('flex items-center', isCollapsed ? 'justify-center' : 'gap-2.5 min-w-0')}
          >
            <UserAvatar circle />
            {!isCollapsed ? (
              <div className="min-w-0 flex-1">
                <p className="text-xs font-medium text-[var(--text-primary)] truncate">
                  {primaryLabel}
                </p>
                {secondaryLabel ? (
                  <p className="text-[11px] text-[var(--text-muted)] truncate">{secondaryLabel}</p>
                ) : null}
              </div>
            ) : null}
          </div>
        </AnimatedSidebarFooter>

        <AnimatedSidebarRail />
      </AnimatedSidebar>

      <AnimatedSidebarInset>
        <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-[var(--border)] bg-[var(--background)] px-4 sm:px-6">
          <div className="flex items-center gap-2.5 min-w-0">
            <AnimatedSidebarTrigger>
              <PanelLeft className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
            </AnimatedSidebarTrigger>
            <span className="text-sm font-medium text-[var(--text-primary)] truncate">
              {activeTitle}
            </span>
          </div>

          <Link
            href="/chat"
            prefetch={true}
            className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--muted)] transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
            <span>Back to chat</span>
          </Link>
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
