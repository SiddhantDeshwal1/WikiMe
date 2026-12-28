'use client';

import React from 'react';
import { usePathname } from 'next/navigation';
import { PenLine } from 'lucide-react';
import { toast } from 'sonner';
import * as Tooltip from '@radix-ui/react-tooltip';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export function TopActions() {
  const pathname = usePathname();
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const toggleIncognitoMode = useUIStore((s) => s.toggleIncognitoMode);
  const messagesCount = useChatStore((s) => s.messages.length);
  const conversationId = useChatStore((s) => s.conversationId);
  const isStreaming = useChatStore((s) => s.isStreaming);

  const hasChatStarted =
    messagesCount > 0 ||
    conversationId !== null ||
    isStreaming ||
    Boolean(pathname?.startsWith('/chat/') && pathname !== '/chat');

  if (hasChatStarted) {
    return null;
  }

  const handleIncognitoClick = () => {
    toggleIncognitoMode();
    const nextState = !isIncognitoMode;
    if (nextState) {
      toast('Private browsing active', {
        description: 'New turns and queries are excluded from persistent memory indexing.',
      });
    } else {
      toast('Standard browsing restored', {
        description: 'Interactions and discoveries are saved to your recall index.',
      });
    }
  };

  return (
    <div className="flex items-center select-none">
      {/* Temporary chat: dashed circle with pen glyph */}
      <Tooltip.Provider delayDuration={150}>
        <Tooltip.Root>
          <Tooltip.Trigger asChild>
            <button
              type="button"
              onClick={handleIncognitoClick}
              aria-label={isIncognitoMode ? 'Turn off temporary chat' : 'Temporary chat'}
              aria-pressed={isIncognitoMode}
              className={cn(
                'w-9 h-9 rounded-full border border-dashed flex items-center justify-center cursor-pointer transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                isIncognitoMode
                  ? 'bg-[var(--accent-soft)] text-[var(--accent-ring)] border-[var(--accent-border)]'
                  : 'border-[var(--gx-pill-border)] text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)]',
              )}
            >
              <PenLine className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content
              side="bottom"
              sideOffset={8}
              collisionPadding={8}
              className="z-50 whitespace-nowrap rounded-lg bg-[var(--gx-composer)] px-3 py-2 text-xs text-[var(--gx-text)] border border-[var(--gx-border)] focus:outline-none"
            >
              {isIncognitoMode ? 'Temporary chat on' : 'Temporary chat'}
              <Tooltip.Arrow className="fill-[var(--gx-composer)]" />
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
    </div>
  );
}

export default TopActions;
