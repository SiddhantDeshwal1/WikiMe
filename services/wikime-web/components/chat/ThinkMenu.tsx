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
  const effort = useUIStore((s) => s.effort);
  const isThinkModeActive = useUIStore((s) => s.isThinkModeActive);
  const setEffort = useUIStore((s) => s.setEffort);
  const isDeepThinking = effort === 'high' || isThinkModeActive;
  const tier = isDeepThinking ? 'High' : effort === 'medium' ? 'Medium' : 'Low';

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={`Reasoning effort: ${tier}`}
          title="Controls reasoning depth and token budget for substantive answers"
          className="h-9 px-3 rounded-full inline-flex items-center gap-1.5 text-[14px] cursor-pointer hover:bg-[var(--gx-pill)] transition-[background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <span className="hidden sm:inline text-[var(--gx-text)]">Effort</span>
          <span className="text-[var(--gx-text-muted)]">{tier}</span>
          <ChevronDown
            className="w-4 h-4 text-[var(--gx-text-muted)]"
            strokeWidth={2}
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="end" sideOffset={8} className="w-56 min-w-[220px]">
        {[
          { value: 'low' as const, label: 'Low', hint: 'Fast direct answers' },
          { value: 'medium' as const, label: 'Medium', hint: 'Balanced reasoning' },
          { value: 'high' as const, label: 'High', hint: 'Deep reasoning' },
        ].map((option) => (
          <DropdownMenuItem
            key={option.value}
            onSelect={() => setEffort(option.value)}
            className="justify-between gap-3 px-3 py-2"
          >
            <span className="flex flex-col">
              <span>{option.label}</span>
              <span className="text-xs text-muted-foreground">{option.hint}</span>
            </span>
            {(isDeepThinking ? 'high' : effort) === option.value && (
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
