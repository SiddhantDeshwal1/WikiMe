'use client';

import React from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { ChevronDown, Check } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';

export function ThinkMenu() {
  const isThinkModeActive = useUIStore((s) => s.isThinkModeActive);
  const setThinkMode = useUIStore((s) => s.setThinkMode);
  const tier = isThinkModeActive ? 'Think' : 'Fast';

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          type="button"
          aria-label={`Reasoning mode: ${tier}`}
          className="h-9 px-3 rounded-full inline-flex items-center gap-1.5 text-[14px] cursor-pointer hover:bg-[var(--gx-pill)] transition-[background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <span className="hidden sm:inline text-[var(--gx-text)]">Recall</span>
          <span className="text-[var(--gx-text-muted)]">{tier}</span>
          <ChevronDown
            className="w-4 h-4 text-[var(--gx-text-muted)]"
            strokeWidth={1.5}
            aria-hidden="true"
          />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          side="top"
          align="end"
          sideOffset={8}
          className="wm-menu z-50 min-w-[200px] rounded-2xl border border-[var(--gx-border)] bg-[var(--gx-composer)] p-1 text-sm text-[var(--gx-text)] focus:outline-none"
        >
          {[
            { value: false, label: 'Fast', hint: 'Quick answers' },
            { value: true, label: 'Think', hint: 'Deeper reasoning' },
          ].map((option) => (
            <DropdownMenu.Item
              key={option.label}
              onSelect={() => setThinkMode(option.value)}
              className="flex items-center justify-between gap-3 px-3 py-2 rounded-xl cursor-pointer hover:bg-[var(--gx-pill)] focus:bg-[var(--gx-pill)] focus:outline-none"
            >
              <span className="flex flex-col">
                <span>{option.label}</span>
                <span className="text-xs text-[var(--gx-text-muted)]">{option.hint}</span>
              </span>
              {isThinkModeActive === option.value && (
                <Check className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              )}
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export default ThinkMenu;
