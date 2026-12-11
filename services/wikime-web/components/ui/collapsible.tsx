'use client';

import {
  createContext,
  useCallback,
  useContext,
  useId,
  useMemo,
  useState,
  type ButtonHTMLAttributes,
  type HTMLAttributes,
  type MouseEvent,
  type ReactNode,
} from 'react';
import { Slot } from '@radix-ui/react-slot';
import { cn } from '@/lib/utils';

interface CollapsibleContextValue {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  contentId: string;
  disabled: boolean;
}

const CollapsibleContext = createContext<CollapsibleContextValue | null>(null);

function useCollapsibleContext(componentName: string): CollapsibleContextValue {
  const context = useContext(CollapsibleContext);
  if (!context) {
    throw new Error(`${componentName} must be used within a Collapsible`);
  }
  return context;
}

export interface CollapsibleProps extends HTMLAttributes<HTMLDivElement> {
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  disabled?: boolean;
  children: ReactNode;
}

export function Collapsible({
  open: controlledOpen,
  defaultOpen = false,
  onOpenChange,
  disabled = false,
  className,
  children,
  ...props
}: CollapsibleProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(defaultOpen);
  const contentId = useId();

  const isControlled = controlledOpen !== undefined;
  const open = isControlled ? controlledOpen : uncontrolledOpen;

  const handleOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (!isControlled) {
        setUncontrolledOpen(nextOpen);
      }
      onOpenChange?.(nextOpen);
    },
    [isControlled, onOpenChange],
  );

  const contextValue = useMemo<CollapsibleContextValue>(
    () => ({
      open,
      onOpenChange: handleOpenChange,
      contentId,
      disabled,
    }),
    [open, handleOpenChange, contentId, disabled],
  );

  return (
    <CollapsibleContext.Provider value={contextValue}>
      <div
        data-slot="collapsible"
        data-state={open ? 'open' : 'closed'}
        data-disabled={disabled ? '' : undefined}
        className={className}
        {...props}
      >
        {children}
      </div>
    </CollapsibleContext.Provider>
  );
}

export interface CollapsibleTriggerProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  asChild?: boolean;
}

export function CollapsibleTrigger({
  asChild = false,
  className,
  disabled: triggerDisabled,
  onClick,
  type = 'button',
  children,
  ...props
}: CollapsibleTriggerProps) {
  const {
    open,
    onOpenChange,
    contentId,
    disabled: contextDisabled,
  } = useCollapsibleContext('CollapsibleTrigger');

  const isDisabled = Boolean(contextDisabled || triggerDisabled);
  const Comp = asChild ? Slot : 'button';

  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    onClick?.(event);
    if (!event.defaultPrevented && !isDisabled) {
      onOpenChange(!open);
    }
  };

  return (
    <Comp
      data-slot="collapsible-trigger"
      data-state={open ? 'open' : 'closed'}
      data-disabled={isDisabled ? '' : undefined}
      aria-expanded={open}
      aria-controls={contentId}
      disabled={!asChild ? isDisabled : undefined}
      type={!asChild ? type : undefined}
      onClick={handleClick}
      className={cn(
        !asChild &&
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7ca6f8)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page,#141415)] disabled:pointer-events-none disabled:opacity-50',
        className,
      )}
      {...props}
    >
      {children}
    </Comp>
  );
}

export type CollapsibleContentProps = HTMLAttributes<HTMLDivElement>;

export function CollapsibleContent({ id, className, children, ...props }: CollapsibleContentProps) {
  const { open, contentId } = useCollapsibleContext('CollapsibleContent');

  return (
    <div
      id={id ?? contentId}
      data-slot="collapsible-content"
      data-state={open ? 'open' : 'closed'}
      data-open={open}
      inert={!open || undefined}
      aria-hidden={!open}
      className={cn('wm-collapse duration-[220ms] motion-reduce:transition-none', className)}
      {...props}
    >
      <div className="min-h-0 overflow-hidden">{children}</div>
    </div>
  );
}
