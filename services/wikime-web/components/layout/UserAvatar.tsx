'use client';

import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { LogOut, User, Folder, Mail } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { logoutSession } from '@/lib/apiClient';
import { cn } from '@/lib/utils';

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

  const initials = computeInitials(displayName, email);
  const primaryLabel = displayName?.trim() || email?.trim() || 'WikiMe User';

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
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          type="button"
          aria-label="User profile menu"
          className={cn(
            'w-[36px] h-[36px] rounded-full bg-[#7F8C8D] flex items-center justify-center cursor-pointer select-none',
            'hover:brightness-110 active:brightness-95 transition-[filter] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#63A8F8]/60',
            className,
          )}
        >
          <span className="text-[12px] font-semibold text-white tracking-wider">{initials}</span>
        </button>
      </DropdownMenu.Trigger>

      <DropdownMenu.Portal>
        <DropdownMenu.Content
          side="top"
          align="start"
          sideOffset={10}
          className="z-50 min-w-[230px] max-w-[280px] rounded-xl border border-[#262626] bg-[#121212] p-1.5 text-sm text-[#EDEDED] shadow-2xl animate-in fade-in-0 zoom-in-95 focus:outline-none"
        >
          <div className="px-3 py-2 space-y-1">
            <p className="text-sm font-medium text-white truncate flex items-center gap-2">
              <User className="w-3.5 h-3.5 shrink-0 text-[#63A8F8]" aria-hidden="true" />
              <span className="truncate">{primaryLabel}</span>
            </p>
            {email?.trim() && (
              <p className="text-xs text-[#A6A6A6] truncate flex items-center gap-2">
                <Mail className="w-3 h-3 shrink-0 text-[#8A8A8A]" aria-hidden="true" />
                <span className="truncate">{email.trim()}</span>
              </p>
            )}
            <p className="text-xs text-[#8A8A8A] truncate flex items-center gap-2">
              <Folder className="w-3 h-3 shrink-0 text-[#A6A6A6]" aria-hidden="true" />
              <span className="truncate">Workspace: {workspaceName}</span>
            </p>
          </div>

          <DropdownMenu.Separator className="h-[1px] bg-[#262626] my-1" />

          <DropdownMenu.Item
            onSelect={() => {
              void handleLogout();
            }}
            disabled={isLoggingOut}
            className="flex items-center gap-2 px-3 py-2 text-sm text-[#FF5555] rounded-lg cursor-pointer hover:bg-[#FF5555]/10 focus:bg-[#FF5555]/10 focus:outline-none transition-colors disabled:opacity-50"
          >
            <LogOut className="w-4 h-4" aria-hidden="true" />
            <span>{isLoggingOut ? 'Logging out...' : 'Log out'}</span>
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export default UserAvatar;
