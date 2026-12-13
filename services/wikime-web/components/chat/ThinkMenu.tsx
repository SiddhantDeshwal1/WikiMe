'use client';

import React from 'react';
import { ChevronDown, Check } from 'lucide-react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { useUIStore } from '@/stores/uiStore';

export function ThinkMenu() {
  const isThinkModeActive = useUIStore((s) => s.isThinkModeActive);
  const setThinkMode = useUIStore((s) => s.setThinkMode);
  const tier = isThinkModeActive ? 'Think' : 'Fast';

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={`Reasoning mode: ${tier}`}
          className="h-9 px-3 rounded-full inline-flex items-center gap-1.5 text-[14px] cursor-pointer hover:bg-[var(--gx-pill)] transition-[background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <span className="hidden sm:inline text-[var(--gx-text)]">Recall</span>
          <span className="text-[var(--gx-text-muted)]">{tier}</span>
          <ChevronDown
            className="w-4 h-4 text-[var(--gx-text-muted)]"
            strokeWidth={2}
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="end" sideOffset={8} className="w-52 min-w-[200px]">
        {[
          { value: false, label: 'Fast', hint: 'Quick answers' },
          { value: true, label: 'Think', hint: 'Deeper reasoning' },
        ].map((option) => (
          <DropdownMenuItem
            key={option.label}
            onSelect={() => setThinkMode(option.value)}
            className="justify-between gap-3 px-3 py-2"
          >
            <span className="flex flex-col">
              <span>{option.label}</span>
              <span className="text-xs text-muted-foreground">{option.hint}</span>
            </span>
            {isThinkModeActive === option.value && (
              <Check
                className="w-4 h-4 text-popover-foreground"
                strokeWidth={2}
                aria-hidden="true"
              />
            )}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default ThinkMenu;
