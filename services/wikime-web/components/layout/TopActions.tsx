'use client';

import React from 'react';
import { Sparkles, Glasses } from 'lucide-react';
import { toast } from 'sonner';
import * as Tooltip from '@radix-ui/react-tooltip';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export function TopActions() {
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const toggleIncognitoMode = useUIStore((s) => s.toggleIncognitoMode);

  const handleUpgradeClick = () => {
    toast.info('WikiMe Pro Upgrade', {
      description: 'Pro membership with unbounded multi-agent indexing and recall unlocks soon.',
    });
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
        description: 'Interactions and discoveries are saved to your neural index.',
      });
    }
  };

  return (
    <div className="absolute top-[24px] right-[30px] z-30 flex items-center gap-[40px] select-none">
      {/* Upgrade Action */}
      <button
        type="button"
        onClick={handleUpgradeClick}
        className="flex items-center gap-2 text-[#63A8F8] hover:opacity-80 transition-opacity focus:outline-none cursor-pointer"
        aria-label="Upgrade to Pro"
      >
        <Sparkles className="w-[22px] h-[22px] text-[#63A8F8]" />
        <span className="text-[18px] font-medium leading-none text-[#63A8F8]">
          Upgrade
        </span>
      </button>

      {/* Incognito Mode Control */}
      <Tooltip.Provider delayDuration={150}>
        <Tooltip.Root>
          <Tooltip.Trigger asChild>
            <button
              type="button"
              onClick={handleIncognitoClick}
              aria-label="Toggle Incognito Mode"
              className={cn(
                'flex items-center justify-center p-2 rounded-lg transition-all cursor-pointer focus:outline-none',
                isIncognitoMode
                  ? 'text-[#63A8F8] drop-shadow-[0_0_8px_rgba(99,168,248,0.7)] bg-[#63A8F8]/10 ring-1 ring-[#63A8F8]/30'
                  : 'text-[#A6A6A6] hover:text-[#EDEDED] hover:bg-white/5'
              )}
            >
              <Glasses className="w-[24px] h-[24px]" />
            </button>
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content
              side="bottom"
              sideOffset={10}
              className="z-50 rounded-lg bg-[#1F1F1F] px-3 py-1.5 text-xs text-[#EDEDED] border border-[#2D2D2D] shadow-xl animate-in fade-in-0 zoom-in-95"
            >
              {isIncognitoMode ? 'Private browsing active' : 'Turn on private browsing'}
              <Tooltip.Arrow className="fill-[#1F1F1F]" />
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
    </div>
  );
}

export default TopActions;
