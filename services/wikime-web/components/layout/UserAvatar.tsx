'use client';

import React, { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Link2, LogOut, Settings, User, Folder, Mail } from 'lucide-react';
import { toast } from 'sonner';
import { useAuthStore } from '@/stores/authStore';
import { clearWorkspaceAndSessionCaches, logoutSession } from '@/lib/apiClient';
import { cn } from '@/lib/utils';
import { ConnectedAccountsModal } from '@/components/auth/ConnectedAccountsModal';

const dropdownMenuItemClass =
  'flex items-center gap-2 px-3 py-2 text-sm text-[var(--text-primary)] rounded-lg cursor-pointer hover:bg-[var(--bg-raised)] focus:bg-[var(--bg-raised)] focus:outline-none transition-[color,background-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none';

interface UserAvatarProps {
  className?: string;
  circle?: boolean;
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

export function UserAvatar({ className, circle = false }: UserAvatarProps) {
  const router = useRouter();
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';
  const clearAuth = useAuthStore((s) => s.clearAuth);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [isConnectedAccountsOpen, setIsConnectedAccountsOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const openingConnectedAccountsRef = useRef(false);

  const initials = computeInitials(displayName, email);
  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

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

  return (
    <>
      <DropdownMenu.Root>
        <DropdownMenu.Trigger asChild>
          <button
            ref={triggerRef}
            type="button"
            aria-label="User profile menu"
            className={cn(
              circle ? 'w-8 h-8 rounded-full' : 'w-8 h-8 rounded-lg',
              'bg-[var(--bg-raised)] border border-[var(--border-hairline)] flex items-center justify-center cursor-pointer select-none shrink-0',
              'hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)] transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              className,
            )}
          >
            <span className="text-xs font-medium text-[var(--text-primary)]">{initials}</span>
          </button>
        </DropdownMenu.Trigger>

        <DropdownMenu.Portal>
          <DropdownMenu.Content
            side="top"
            align="start"
            sideOffset={8}
            onCloseAutoFocus={(event) => {
              if (openingConnectedAccountsRef.current) {
                event.preventDefault();
                openingConnectedAccountsRef.current = false;
              }
            }}
            className="wm-menu z-50 min-w-[240px] max-w-[280px] rounded-xl border border-[var(--border-strong)] bg-[var(--bg-card)] p-1 text-sm text-[var(--text-primary)] focus:outline-none"
          >
            <div className="px-3 py-2 space-y-1">
              <p className="text-sm font-medium text-[var(--text-primary)] truncate flex items-center gap-2">
                <User
                  className="w-4 h-4 shrink-0 text-[var(--text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">{primaryLabel}</span>
              </p>
              {email?.trim() && (
                <p className="text-xs text-[var(--text-secondary)] truncate flex items-center gap-2">
                  <Mail
                    className="w-4 h-4 shrink-0 text-[var(--text-muted)]"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  />
                  <span className="truncate">{email.trim()}</span>
                </p>
              )}
              <p className="text-xs text-[var(--text-muted)] truncate flex items-center gap-2">
                <Folder
                  className="w-4 h-4 shrink-0 text-[var(--text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Workspace: {workspaceName}</span>
              </p>
            </div>

            <DropdownMenu.Separator className="h-px bg-[var(--border-hairline)] my-1" />

            <DropdownMenu.Item
              onSelect={() => {
                router.push('/profile');
              }}
              className={dropdownMenuItemClass}
            >
              <User
                className="w-4 h-4 text-[var(--text-muted)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>Profile</span>
            </DropdownMenu.Item>

            <DropdownMenu.Item
              onSelect={() => {
                router.push('/settings');
              }}
              className={dropdownMenuItemClass}
            >
              <Settings
                className="w-4 h-4 text-[var(--text-muted)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>Settings</span>
            </DropdownMenu.Item>

            <DropdownMenu.Item
              onSelect={() => {
                openingConnectedAccountsRef.current = true;
                triggerRef.current?.focus();
                setIsConnectedAccountsOpen(true);
              }}
              className={dropdownMenuItemClass}
            >
              <Link2
                className="w-4 h-4 text-[var(--text-muted)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span>Connected accounts</span>
            </DropdownMenu.Item>

            <DropdownMenu.Separator className="h-px bg-[var(--border-hairline)] my-1" />

            <DropdownMenu.Item
              onSelect={() => {
                void handleLogout();
              }}
              disabled={isLoggingOut}
              className="flex items-center gap-2 px-3 py-2 text-sm text-[var(--semantic-negative-text)] rounded-lg cursor-pointer hover:bg-[var(--semantic-negative-soft)] focus:bg-[var(--semantic-negative-soft)] focus:outline-none transition-[color,background-color,opacity] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none disabled:opacity-50"
            >
              <LogOut className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span>{isLoggingOut ? 'Logging out' : 'Log out'}</span>
            </DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>

      <ConnectedAccountsModal
        open={isConnectedAccountsOpen}
        onOpenChange={setIsConnectedAccountsOpen}
      />
    </>
  );
}

export default UserAvatar;
