'use client';

import React, { useCallback, useContext, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { QueryClientContext } from '@tanstack/react-query';
import {
  ChevronDown,
  CircleUserRound,
  CreditCard,
  LogOut,
  Settings,
  type LucideIcon,
} from 'lucide-react';
import { toast } from 'sonner';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Gauge, getUsageLimitColor } from '@/components/ui/gauge';
import { useTokenUsageSummary } from '@/hooks/useTokenUsageSummary';
import { clearWorkspaceAndSessionCaches, logoutSession } from '@/lib/apiClient';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';

interface ProfileMenuItem {
  label: string;
  href: string;
  icon: LucideIcon;
}

const PROFILE_ITEMS: readonly ProfileMenuItem[] = [
  { label: 'My Profile', href: '/profile', icon: CircleUserRound },
  { label: 'My Subscription', href: '/settings/subscription', icon: CreditCard },
];

export interface UserAvatarProps {
  className?: string;
  circle?: boolean;
  showChevron?: boolean;
  expandedLabel?: React.ReactNode;
  side?: 'top' | 'right' | 'bottom' | 'left';
  align?: 'start' | 'center' | 'end';
  sideOffset?: number;
}

function computeInitials(displayName?: string | null, email?: string | null): string {
  const name = displayName?.trim();
  if (name) {
    const parts = name.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) {
      return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
    }
    return parts[0].slice(0, 2).toUpperCase();
  }

  const trimmedEmail = email?.trim();
  if (trimmedEmail) {
    const localPart = trimmedEmail.split('@')[0] || '';
    const segments = localPart.split(/[._-]+/).filter(Boolean);
    if (segments.length >= 2) {
      return `${segments[0][0]}${segments[1][0]}`.toUpperCase();
    }
    if (segments.length === 1) {
      return segments[0].slice(0, 2).toUpperCase();
    }
  }

  return 'WM';
}

function WeeklyLimitCard({
  percentRemaining,
  isLoading = false,
}: {
  percentRemaining: number;
  isLoading?: boolean;
}) {
  const clampedPercent = Number.isFinite(percentRemaining)
    ? Math.max(0, Math.min(100, percentRemaining))
    : 100;
  const roundedPercent = Math.round(clampedPercent);
  const limitColor = getUsageLimitColor(clampedPercent);

  return (
    <div
      data-slot="weekly-limit-card"
      aria-label={`Weekly limit: ${roundedPercent}% left`}
      className="flex items-center justify-between gap-3 rounded-xl bg-black px-2.5 py-2 select-none"
    >
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-center justify-between gap-2 text-xs">
          <span className="font-medium text-popover-foreground">Weekly limit</span>
          <span className="tabular-nums text-muted-foreground">
            {isLoading ? '—' : `${roundedPercent}% left`}
          </span>
        </div>
        <div
          role="progressbar"
          aria-label="Weekly limit remaining"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={roundedPercent}
          className="h-1.5 w-full overflow-hidden rounded-full bg-white/10"
        >
          <div
            className="h-full rounded-full transition-[width] duration-300 motion-reduce:transition-none"
            style={{
              width: `${clampedPercent}%`,
              backgroundColor: limitColor,
            }}
          />
        </div>
      </div>

      <Gauge
        size={34}
        strokeWidth={11}
        value={clampedPercent}
        showValue={false}
        primary={limitColor}
        secondary="rgba(255,255,255,0.16)"
        aria-hidden="true"
      />
    </div>
  );
}

function LiveWeeklyLimitRow() {
  const { windows, isLoading } = useTokenUsageSummary();
  return (
    <WeeklyLimitCard percentRemaining={windows.weekly.percentRemaining} isLoading={isLoading} />
  );
}

function WeeklyLimitSection() {
  const queryClient = useContext(QueryClientContext);
  if (!queryClient) {
    return <WeeklyLimitCard percentRemaining={100} />;
  }
  return <LiveWeeklyLimitRow />;
}

export function UserAvatar({
  className,
  circle = false,
  showChevron = false,
  expandedLabel,
  side = 'top',
  align = 'start',
  sideOffset = 8,
}: UserAvatarProps) {
  const router = useRouter();
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const clearAuth = useAuthStore((s) => s.clearAuth);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const prefetchedRef = useRef(false);

  const initials = computeInitials(displayName, email);
  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';
  const secondaryEmail = email?.trim() || '';

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    const connectedProvider = params.get('connected')?.toLowerCase();
    if (connectedProvider !== 'google' && connectedProvider !== 'github') {
      return;
    }

    const providerLabel = connectedProvider === 'google' ? 'Google' : 'GitHub';
    toast.success(`${providerLabel} account connected.`);

    params.delete('connected');
    const nextSearch = params.toString();
    const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ''}${window.location.hash}`;
    window.history.replaceState(window.history.state, '', nextUrl);
  }, []);

  const prefetchMenuRoutes = useCallback(() => {
    if (prefetchedRef.current) return;
    prefetchedRef.current = true;
    router.prefetch?.('/profile');
    router.prefetch?.('/settings');
    router.prefetch?.('/settings/subscription');
  }, [router]);

  const handleLogout = async () => {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await logoutSession();
    } catch {
      // Clear local session even if network logout fails
    } finally {
      clearAuth();
      clearWorkspaceAndSessionCaches();
      setIsLoggingOut(false);
      router.replace('/login');
    }
  };

  const hasExpandedContent = Boolean(expandedLabel) || showChevron;

  return (
    <DropdownMenu
      onOpenChange={(open) => {
        if (open) {
          prefetchMenuRoutes();
        }
      }}
    >
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label="User profile menu"
          onMouseEnter={prefetchMenuRoutes}
          onFocus={prefetchMenuRoutes}
          className={cn(
            hasExpandedContent
              ? 'flex w-full items-center gap-2.5 rounded-xl px-2 py-1.5 text-left cursor-pointer select-none hover:bg-[var(--gx-active-row)]/70 transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]'
              : cn(
                  circle ? 'size-8 rounded-full' : 'size-8 rounded-lg',
                  'flex items-center justify-center cursor-pointer select-none shrink-0',
                  'hover:brightness-110 transition-[color,background-color,border-color,filter] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                ),
            className,
          )}
        >
          <Avatar
            className={cn(
              circle ? 'size-8 rounded-full' : 'size-8 rounded-lg',
              'border border-[var(--border-hairline)] bg-[var(--bg-raised)]',
            )}
          >
            <AvatarFallback
              className={cn(
                circle ? 'rounded-full' : 'rounded-lg',
                'bg-[var(--bg-raised)] text-xs font-medium text-[var(--text-primary)]',
              )}
            >
              {initials}
            </AvatarFallback>
          </Avatar>
          {expandedLabel && <span className="min-w-0 flex-1 truncate">{expandedLabel}</span>}
          {showChevron && (
            <ChevronDown
              className="size-4 shrink-0 text-[var(--gx-text-muted)]"
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
        </button>
      </DropdownMenuTrigger>

      <DropdownMenuContent side={side} align={align} sideOffset={sideOffset} className="bg-black">
        <DropdownMenuLabel className="flex items-center gap-3 px-2 py-2 font-normal">
          <div className="relative shrink-0">
            <Avatar className="size-10 border border-border bg-secondary">
              <AvatarFallback className="bg-secondary text-sm font-medium text-foreground">
                {initials}
              </AvatarFallback>
            </Avatar>
            <span
              aria-hidden="true"
              className="absolute right-0 bottom-0 size-2.5 rounded-full bg-green-600 ring-2 ring-popover"
            />
          </div>
          <div className="flex min-w-0 flex-1 flex-col">
            <span className="truncate text-sm font-medium text-popover-foreground">
              {primaryLabel}
            </span>
            {secondaryEmail && (
              <span className="truncate text-xs text-muted-foreground">{secondaryEmail}</span>
            )}
          </div>
        </DropdownMenuLabel>

        <DropdownMenuSeparator />

        <DropdownMenuGroup>
          {PROFILE_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <DropdownMenuItem key={item.href} asChild>
                <Link href={item.href} prefetch>
                  <Icon size={20} strokeWidth={2} aria-hidden="true" />
                  <span>{item.label}</span>
                </Link>
              </DropdownMenuItem>
            );
          })}
        </DropdownMenuGroup>

        <DropdownMenuSeparator />

        <DropdownMenuGroup>
          <WeeklyLimitSection />
        </DropdownMenuGroup>

        <DropdownMenuSeparator />

        <DropdownMenuGroup>
          <DropdownMenuItem asChild>
            <Link href="/settings" prefetch>
              <Settings size={20} strokeWidth={2} aria-hidden="true" />
              <span>Account Settings</span>
            </Link>
          </DropdownMenuItem>
        </DropdownMenuGroup>

        <DropdownMenuSeparator />

        <DropdownMenuItem
          variant="destructive"
          disabled={isLoggingOut}
          onSelect={() => {
            void handleLogout();
          }}
        >
          <LogOut size={20} strokeWidth={2} aria-hidden="true" />
          <span>{isLoggingOut ? 'Signing out...' : 'Signout'}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default UserAvatar;
