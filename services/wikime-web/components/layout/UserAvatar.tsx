'use client';

import React from 'react';
import { useRouter } from 'next/navigation';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { LogOut, User, Folder } from 'lucide-react';
import { useAuthStore } from '@/stores/authStore';
import { cn } from '@/lib/utils';

interface UserAvatarProps {
  className?: string;
}

export function UserAvatar({ className }: UserAvatarProps) {
  const router = useRouter();
  const displayName = useAuthStore((s) => s.displayName) || 'Man37';
  const clearAuth = useAuthStore((s) => s.clearAuth);

  const handleLogout = () => {
    clearAuth();
    router.push('/login');
  };

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          type="button"
          aria-label="User profile menu"
          className={cn(
            'w-[36px] h-[36px] rounded-full bg-[#7F8C8D] flex items-center justify-center cursor-pointer select-none',
            'hover:brightness-110 active:brightness-95 transition-[filter] focus:outline-none focus:ring-2 focus:ring-[#63A8F8]/50',
            className
          )}
        >
          <span className="text-[12px] font-semibold text-white tracking-wider">
            SD
          </span>
        </button>
      </DropdownMenu.Trigger>

      <DropdownMenu.Portal>
        <DropdownMenu.Content
          side="top"
          align="start"
          sideOffset={10}
          className="z-50 min-w-[220px] rounded-xl border border-[#262626] bg-[#121212] p-1.5 text-sm text-[#EDEDED] shadow-2xl animate-in fade-in-0 zoom-in-95 focus:outline-none"
        >
          <div className="px-3 py-2">
            <p className="text-sm font-medium text-white truncate flex items-center gap-2">
              <User className="w-3.5 h-3.5 text-[#63A8F8]" />
              {displayName} (@siddhantdeshwal1)
            </p>
            <p className="text-xs text-[#8A8A8A] mt-1 flex items-center gap-2">
              <Folder className="w-3 h-3 text-[#A6A6A6]" />
              Workspace: Personal
            </p>
          </div>

          <DropdownMenu.Separator className="h-[1px] bg-[#262626] my-1" />

          <DropdownMenu.Item
            onClick={handleLogout}
            className="flex items-center gap-2 px-3 py-2 text-sm text-[#FF5555] rounded-lg cursor-pointer hover:bg-[#FF5555]/10 focus:bg-[#FF5555]/10 focus:outline-none transition-colors"
          >
            <LogOut className="w-4 h-4" />
            <span>Log out</span>
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export default UserAvatar;
