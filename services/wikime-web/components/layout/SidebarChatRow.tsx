'use client';

import React, { useEffect, useRef, useState } from 'react';
import {
  Link2,
  Lock,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Share2,
  Trash2,
  Unlock,
} from 'lucide-react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { cn } from '@/lib/utils';

const focusRing =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

export interface SidebarChatRowProps {
  id: string;
  title: string;
  isSelected: boolean;
  isLoading: boolean;
  isPinned: boolean;
  isLocked: boolean;
  isDeleting: boolean;
  onSelect: () => void;
  onTogglePin: () => void;
  onRename: (nextTitle: string) => void;
  onShare: () => void;
  onCopyLink: () => void;
  onToggleLock: () => void;
  onDelete: () => void;
}

export function SidebarChatRow({
  id,
  title,
  isSelected,
  isLoading,
  isPinned,
  isLocked,
  isDeleting,
  onSelect,
  onTogglePin,
  onRename,
  onShare,
  onCopyLink,
  onToggleLock,
  onDelete,
}: SidebarChatRowProps) {
  const [isMenuOpen, setIsMenuOpen] = useState(false);
  const [isRenaming, setIsRenaming] = useState(false);
  const [draftTitle, setDraftTitle] = useState(title);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setDraftTitle(title);
  }, [title]);

  useEffect(() => {
    if (isRenaming) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [isRenaming]);

  const commitRename = () => {
    const trimmed = draftTitle.trim();
    setIsRenaming(false);
    if (!trimmed || trimmed === title) {
      setDraftTitle(title);
      return;
    }
    onRename(trimmed);
  };

  const cancelRename = () => {
    setDraftTitle(title);
    setIsRenaming(false);
  };

  if (isRenaming) {
    return (
      <li className="px-1 py-0.5" data-chat-row-id={id}>
        <input
          ref={inputRef}
          type="text"
          value={draftTitle}
          onChange={(e) => setDraftTitle(e.target.value)}
          onBlur={commitRename}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              commitRename();
            } else if (e.key === 'Escape') {
              e.preventDefault();
              cancelRename();
            }
          }}
          aria-label={`Rename ${title}`}
          className="w-full h-9 px-2.5 rounded-xl bg-[var(--gx-active-row)] border border-[var(--accent-border)] text-[14px] text-[var(--gx-text)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
        />
      </li>
    );
  }

  return (
    <li
      data-chat-row-id={id}
      data-pinned={isPinned ? 'true' : undefined}
      data-locked={isLocked ? 'true' : undefined}
      className={cn(
        'group/chat relative flex items-center rounded-xl transition-[color,background-color] duration-150 motion-reduce:transition-none',
        isSelected || isMenuOpen
          ? 'bg-[var(--gx-active-row)] text-[var(--gx-text)]'
          : 'text-[var(--gx-text-nav)] hover:bg-[var(--gx-active-row)]/70',
      )}
    >
      <button
        type="button"
        disabled={isLoading || isDeleting}
        onClick={onSelect}
        className={cn(
          'flex-1 min-w-0 h-10 pl-3 pr-2 rounded-xl flex items-center gap-2 text-[14px] font-normal cursor-pointer text-left disabled:opacity-60',
          (isPinned || isLocked) && 'group-hover/chat:pr-1',
          focusRing,
        )}
        title={title}
      >
        <span className="truncate">{title}</span>
      </button>

      {/* Resting status indicators when pinned or locked (hidden on hover/focus/menu open) */}
      {(isPinned || isLocked) && (
        <span
          aria-hidden="true"
          className={cn(
            'pointer-events-none shrink-0 flex items-center gap-1 pr-2.5 text-[var(--gx-text-meta)]',
            isMenuOpen ? 'hidden' : 'group-hover/chat:hidden group-focus-within/chat:hidden',
          )}
        >
          {isPinned && <Pin className="w-3.5 h-3.5" strokeWidth={2} />}
          {isLocked && <Lock className="w-3.5 h-3.5" strokeWidth={2} />}
        </span>
      )}

      {/* Hover / focus / menu-open action controls: Pin + Triple dots submenu */}
      <div
        className={cn(
          'shrink-0 items-center gap-0.5 pr-1.5',
          isMenuOpen ? 'flex' : 'hidden group-hover/chat:flex group-focus-within/chat:flex',
        )}
      >
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onTogglePin();
          }}
          aria-label={isPinned ? `Unpin ${title}` : `Pin ${title}`}
          aria-pressed={isPinned}
          title={isPinned ? 'Unpin chat' : 'Pin chat'}
          className={cn(
            'w-7 h-7 rounded-lg flex items-center justify-center cursor-pointer text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-colors duration-150 motion-reduce:transition-none',
            isPinned && 'text-[var(--gx-text)]',
            focusRing,
          )}
        >
          {isPinned ? (
            <PinOff className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
          ) : (
            <Pin className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
          )}
        </button>

        <DropdownMenu open={isMenuOpen} onOpenChange={setIsMenuOpen}>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              onClick={(e) => e.stopPropagation()}
              aria-label={`More options for ${title}`}
              title="More options"
              className={cn(
                'w-7 h-7 rounded-lg flex items-center justify-center cursor-pointer text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-colors duration-150 motion-reduce:transition-none',
                isMenuOpen && 'bg-[var(--gx-pill)] text-[var(--gx-text)]',
                focusRing,
              )}
            >
              <MoreHorizontal className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            side="right"
            align="start"
            sideOffset={6}
            className="w-44 rounded-xl border border-[var(--border-strong)] bg-black p-1"
            onClick={(e) => e.stopPropagation()}
          >
            <DropdownMenuItem
              onSelect={() => {
                onTogglePin();
              }}
              className="gap-2.5"
            >
              {isPinned ? (
                <PinOff className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              ) : (
                <Pin className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              )}
              <span>{isPinned ? 'Unpin' : 'Pin'}</span>
            </DropdownMenuItem>

            <DropdownMenuItem
              onSelect={() => {
                setIsMenuOpen(false);
                // Defer focus until after Radix menu closes and releases focus trap.
                window.setTimeout(() => setIsRenaming(true), 0);
              }}
              className="gap-2.5"
            >
              <Pencil className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              <span>Rename</span>
            </DropdownMenuItem>

            <DropdownMenuItem
              onSelect={() => {
                onShare();
              }}
              className="gap-2.5"
            >
              <Share2 className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              <span>Share</span>
            </DropdownMenuItem>

            <DropdownMenuItem
              onSelect={() => {
                onCopyLink();
              }}
              className="gap-2.5"
            >
              <Link2 className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              <span>Copy link</span>
            </DropdownMenuItem>

            <DropdownMenuItem
              onSelect={() => {
                onToggleLock();
              }}
              className="gap-2.5"
            >
              {isLocked ? (
                <Unlock className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              ) : (
                <Lock className="w-4 h-4 text-[var(--gx-text-muted)]" strokeWidth={2} />
              )}
              <span>{isLocked ? 'Unlock' : 'Lock'}</span>
            </DropdownMenuItem>

            <DropdownMenuSeparator />

            <DropdownMenuItem
              disabled={isLocked || isDeleting}
              onSelect={() => {
                if (!isLocked) onDelete();
              }}
              className="gap-2.5 text-[var(--semantic-negative-text)] focus:text-[var(--semantic-negative-text)] focus:bg-[var(--semantic-negative-soft)] data-[disabled]:opacity-40"
            >
              <Trash2 className="w-4 h-4" strokeWidth={2} />
              <span>{isLocked ? 'Delete chat (locked)' : 'Delete chat'}</span>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </li>
  );
}
