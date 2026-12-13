'use client';

import { createContext, useContext, useMemo, type HTMLAttributes, type ReactNode } from 'react';
import { AlertCircle, Check, ChevronDown } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Badge } from '@/components/ui/badge';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { ShimmerText } from '@/components/ui/text-shimmer';

export type ThoughtStepStatus = 'pending' | 'active' | 'done' | 'error';

interface ThoughtChainStepContextValue {
  status: ThoughtStepStatus;
  isLast?: boolean;
}

const ThoughtChainStepContext = createContext<ThoughtChainStepContextValue | null>(null);

export interface ThoughtChainProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  className?: string;
}

export function ThoughtChain({ children, className, ...props }: ThoughtChainProps) {
  return (
    <div data-slot="thought-chain" className={cn('flex flex-col', className)} {...props}>
      {children}
    </div>
  );
}

export interface ThoughtChainStepProps {
  status?: ThoughtStepStatus;
  isLast?: boolean;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
  className?: string;
}

export function ThoughtChainStep({
  status = 'pending',
  isLast,
  open,
  defaultOpen,
  onOpenChange,
  children,
  className,
}: ThoughtChainStepProps) {
  const contextValue = useMemo<ThoughtChainStepContextValue>(
    () => ({ status, isLast }),
    [status, isLast],
  );

  return (
    <ThoughtChainStepContext.Provider value={contextValue}>
      <Collapsible
        open={open}
        defaultOpen={defaultOpen}
        onOpenChange={onOpenChange}
        data-slot="thought-chain-step"
        data-status={status}
        className={cn('group/step relative', className)}
      >
        {children}
        {!isLast && (
          <span
            aria-hidden="true"
            className="pointer-events-none absolute left-[9.5px] top-[28px] -bottom-[4px] w-px bg-[var(--border-strong,rgba(237,237,237,0.14))] group-last/step:hidden"
          />
        )}
      </Collapsible>
    </ThoughtChainStepContext.Provider>
  );
}

export interface ThoughtChainTriggerProps {
  children: ReactNode;
  status?: ThoughtStepStatus;
  showStatusBadge?: boolean;
  className?: string;
}

function StepStatusIcon({ status }: { status: ThoughtStepStatus }) {
  switch (status) {
    case 'active':
      return (
        <span
          aria-hidden="true"
          className="relative flex size-5 shrink-0 items-center justify-center"
        >
          <svg
            viewBox="0 0 20 20"
            fill="none"
            className="wm-spin-750 size-5 animate-spin [animation-duration:750ms] motion-reduce:animate-none"
          >
            <circle cx="10" cy="10" r="8" stroke="#4b83f2" strokeOpacity="0.25" strokeWidth="2" />
            <path d="M18 10a8 8 0 0 0-8-8" stroke="#7ca6f8" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </span>
      );
    case 'done':
      return (
        <span
          aria-hidden="true"
          className="flex size-5 shrink-0 items-center justify-center rounded-full bg-[#4cc38a] text-[#ffffff]"
        >
          <Check className="size-3" strokeWidth={2.5} />
        </span>
      );
    case 'error':
      return (
        <span
          aria-hidden="true"
          className="flex size-5 shrink-0 items-center justify-center rounded-full border border-[#e5484d]/45 bg-[#e5484d]/15 text-[#f2a2a5]"
        >
          <AlertCircle className="size-3.5" strokeWidth={2} />
        </span>
      );
    case 'pending':
    default:
      return (
        <span
          aria-hidden="true"
          className="size-5 shrink-0 rounded-full border border-[#525252]/70 bg-transparent"
        />
      );
  }
}

export function ThoughtChainTrigger({
  children,
  status: statusProp,
  showStatusBadge = true,
  className,
}: ThoughtChainTriggerProps) {
  const stepContext = useContext(ThoughtChainStepContext);
  const status: ThoughtStepStatus = statusProp ?? stepContext?.status ?? 'pending';

  return (
    <CollapsibleTrigger
      data-slot="thought-chain-trigger"
      data-status={status}
      className={cn(
        'group/trigger flex w-full cursor-pointer items-center gap-3.5 rounded-md py-1.5 text-left select-none transition-colors duration-150 motion-reduce:transition-none',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7ca6f8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)]',
        className,
      )}
    >
      <StepStatusIcon status={status} />

      <span className="flex min-w-0 flex-1 items-center gap-2">
        {status === 'active' ? (
          <ShimmerText className="text-[13.5px] font-medium leading-5">{children}</ShimmerText>
        ) : (
          <span
            className={cn(
              'text-[13.5px] leading-5 transition-colors duration-150 motion-reduce:transition-none',
              status === 'pending' &&
                'font-normal text-[var(--text-muted,#85858b)] group-hover/trigger:text-[var(--text-secondary,#a1a1a6)]',
              status === 'done' && 'font-medium text-[var(--text-primary,#ededed)]',
              status === 'error' && 'font-medium text-[var(--semantic-negative-text,#f2a2a5)]',
            )}
          >
            {children}
          </span>
        )}

        {status === 'active' && showStatusBadge && (
          <Badge variant="outline" className="border-[#4b83f2]/35 bg-[#4b83f2]/15 text-[#7ca6f8]">
            In progress
          </Badge>
        )}
      </span>

      <ChevronDown
        aria-hidden="true"
        strokeWidth={2}
        className="ml-auto size-4 shrink-0 text-[var(--text-muted,#85858b)] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none group-aria-expanded/trigger:rotate-180 group-hover/trigger:text-[var(--text-secondary,#a1a1a6)]"
      />
    </CollapsibleTrigger>
  );
}

export interface ThoughtChainContentProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  className?: string;
}

export function ThoughtChainContent({ children, className, ...props }: ThoughtChainContentProps) {
  return (
    <CollapsibleContent>
      <div
        data-slot="thought-chain-content"
        className={cn('flex flex-col gap-1.5 pl-[34px] pb-3 pt-0.5', className)}
        {...props}
      >
        {children}
      </div>
    </CollapsibleContent>
  );
}

export interface ThoughtChainItemProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  className?: string;
}

export function ThoughtChainItem({ children, className, ...props }: ThoughtChainItemProps) {
  return (
    <div
      data-slot="thought-chain-item"
      className={cn(
        'wm-thought-item text-[13px] leading-relaxed text-[var(--text-secondary,#a1a1a6)]',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}
