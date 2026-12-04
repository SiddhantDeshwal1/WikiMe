'use client';

import React, { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Link2, LogOut, User, Folder, Mail } from 'lucide-react';
import { toast } from 'sonner';
import { useAuthStore } from '@/stores/authStore';
import { logoutSession } from '@/lib/apiClient';
import { cn } from '@/lib/utils';
import { ConnectedAccountsModal } from '@/components/auth/ConnectedAccountsModal';

interface UserAvatarProps {
  className?: string;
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

export function UserAvatar({ className }: UserAvatarProps) {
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
              'w-8 h-8 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.12] flex items-center justify-center cursor-pointer select-none shrink-0',
              'hover:bg-[#2C2C2F] hover:border-[#EDEDED]/[0.14] transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
              className,
            )}
          >
            <span className="text-xs font-medium text-[#EDEDED]">{initials}</span>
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
            className="z-50 min-w-[232px] max-w-[280px] rounded-xl border border-[#EDEDED]/[0.14] bg-[#19191B] p-1.5 text-sm text-[#EDEDED] animate-in fade-in-0 zoom-in-95 focus:outline-none"
          >
            <div className="px-3 py-2 space-y-1">
              <p className="text-sm font-medium text-[#EDEDED] truncate flex items-center gap-2">
                <User
                  className="w-4 h-4 shrink-0 text-[#85858B]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">{primaryLabel}</span>
              </p>
              {email?.trim() && (
                <p className="text-xs text-[#A1A1A6] truncate flex items-center gap-2">
                  <Mail
                    className="w-4 h-4 shrink-0 text-[#85858B]"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  />
                  <span className="truncate">{email.trim()}</span>
                </p>
              )}
              <p className="text-xs text-[#85858B] truncate flex items-center gap-2">
                <Folder
                  className="w-4 h-4 shrink-0 text-[#85858B]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                <span className="truncate">Workspace: {workspaceName}</span>
              </p>
            </div>

            <DropdownMenu.Separator className="h-px bg-[#EDEDED]/[0.08] my-1" />

            <DropdownMenu.Item
              onSelect={() => {
                openingConnectedAccountsRef.current = true;
                triggerRef.current?.focus();
                setIsConnectedAccountsOpen(true);
              }}
              className="flex items-center gap-2 px-3 py-2 text-sm text-[#EDEDED] rounded-lg cursor-pointer hover:bg-[#232325] focus:bg-[#232325] focus:outline-none transition-[color,background-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150"
            >
              <Link2 className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} aria-hidden="true" />
              <span>Connected accounts</span>
            </DropdownMenu.Item>

            <DropdownMenu.Separator className="h-px bg-[#EDEDED]/[0.08] my-1" />

            <DropdownMenu.Item
              onSelect={() => {
                void handleLogout();
              }}
              disabled={isLoggingOut}
              className="flex items-center gap-2 px-3 py-2 text-sm text-[#E5484D] rounded-lg cursor-pointer hover:bg-[#E5484D]/10 focus:bg-[#E5484D]/10 focus:outline-none transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 disabled:opacity-50"
            >
              <LogOut className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span>{isLoggingOut ? 'Logging out...' : 'Log out'}</span>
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
