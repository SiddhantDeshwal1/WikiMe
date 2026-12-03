'use client';

import React from 'react';
import { Plus, Glasses } from 'lucide-react';
import { toast } from 'sonner';
import * as Tooltip from '@radix-ui/react-tooltip';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export function TopActions() {
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const toggleIncognitoMode = useUIStore((s) => s.toggleIncognitoMode);

  const handleQuickCaptureClick = () => {
    useUIStore.getState().setQuickCaptureOpen(true);
  };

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
    <div className="flex items-center gap-2 select-none">
      {/* Quick Capture Trigger */}
      <button
        type="button"
        onClick={handleQuickCaptureClick}
        aria-label="Quick capture"
        className="h-8 px-2.5 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-xs font-medium text-[#A1A1A6] hover:text-[#EDEDED] hover:bg-[#2C2C2F] hover:border-[#EDEDED]/[0.14] flex items-center gap-2 cursor-pointer transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70"
      >
        <Plus className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} aria-hidden="true" />
        <span>Quick capture</span>
        <kbd className="hidden sm:inline-flex items-center px-1.5 py-0.5 rounded bg-[#19191B] border border-[#EDEDED]/[0.08] font-mono text-[11px] leading-none text-[#85858B]">
          ⌘⇧K
        </kbd>
      </button>

      {/* Private Mode / Incognito Control */}
      <Tooltip.Provider delayDuration={150}>
        <Tooltip.Root>
          <Tooltip.Trigger asChild>
            <button
              type="button"
              onClick={handleIncognitoClick}
              aria-label="Toggle Incognito Mode"
              aria-pressed={isIncognitoMode}
              className={cn(
                'h-8 px-2.5 rounded-lg border flex items-center gap-1.5 text-xs font-medium cursor-pointer transition-[color,background-color,border-color,opacity,transform] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
                isIncognitoMode
                  ? 'bg-[#E09F3E]/12 text-[#E09F3E] border-[#E09F3E]/30'
                  : 'bg-transparent border-transparent text-[#85858B] hover:text-[#EDEDED] hover:bg-[#2C2C2F]',
              )}
            >
              <Glasses className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span className="hidden sm:inline">Private mode</span>
            </button>
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content
              side="bottom"
              sideOffset={8}
              className="z-50 rounded-lg bg-[#19191B] px-3 py-1.5 text-xs text-[#EDEDED] border border-[#EDEDED]/[0.14] animate-in fade-in-0 zoom-in-95"
            >
              {isIncognitoMode ? 'Private browsing active' : 'Turn on private browsing'}
              <Tooltip.Arrow className="fill-[#19191B]" />
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
    </div>
  );
}

export default TopActions;
