'use client';

import * as React from 'react';
import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from 'lucide-react';
import { cn } from '@/lib/utils';

export type AlertVariant = 'success' | 'info' | 'warning' | 'error';

export interface AlertStackItem {
  id: string | number;
  variant: AlertVariant;
  title: string;
  body?: string;
}

export const ALERT_VARIANT_CONFIG: Record<
  AlertVariant,
  { icon: typeof CircleCheck; accent: string; border: string }
> = {
  success: {
    icon: CircleCheck,
    accent: 'text-success',
    border: 'border-success',
  },
  info: {
    icon: Info,
    accent: 'text-foreground',
    border: 'border-foreground',
  },
  warning: {
    icon: TriangleAlert,
    accent: 'text-warning',
    border: 'border-warning',
  },
  error: {
    icon: CircleAlert,
    accent: 'text-destructive',
    border: 'border-destructive',
  },
};

const EXIT_DURATION_MS = 150;

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export interface AlertCardProps {
  variant: AlertVariant;
  title: string;
  body?: string;
  onDismiss?: () => void;
  exiting?: boolean;
  className?: string;
}

/** Single semantic status card whose border color matches its status icon accent. */
export function AlertCard({
  variant,
  title,
  body,
  onDismiss,
  exiting = false,
  className,
}: AlertCardProps) {
  const { icon: Icon, accent, border } = ALERT_VARIANT_CONFIG[variant];

  return (
    <div
      role={variant === 'error' || variant === 'warning' ? 'alert' : 'status'}
      data-variant={variant}
      data-exiting={exiting ? 'true' : undefined}
      className={cn(
        'wm-alert-enter flex items-start gap-3 rounded-2xl border bg-background p-4 shadow-sm transition-all duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        border,
        exiting && 'pointer-events-none opacity-0 scale-[0.98]',
        className,
      )}
    >
      <Icon className={cn('mt-0.5 size-5 shrink-0', accent)} strokeWidth={2} aria-hidden="true" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="text-sm font-semibold">{title}</span>
        {body ? <span className="text-xs text-muted-foreground">{body}</span> : null}
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss"
          className="shrink-0 text-muted-foreground transition-colors hover:text-foreground cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] rounded-sm"
        >
          <X className="size-4" strokeWidth={2} aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}

export interface AlertStackProps {
  items?: AlertStackItem[];
  defaultItems?: AlertStackItem[];
  onDismiss?: (id: AlertStackItem['id']) => void;
  emptyMessage?: React.ReactNode;
  hideEmptyState?: boolean;
  className?: string;
}

/** Stacked alert list supporting controlled/uncontrolled dismissal with smooth 150ms exit motion. */
export function AlertStack({
  items,
  defaultItems = [],
  onDismiss,
  emptyMessage = "You're all caught up.",
  hideEmptyState = false,
  className,
}: AlertStackProps) {
  const isControlled = items !== undefined;
  const [internalItems, setInternalItems] = React.useState<AlertStackItem[]>(defaultItems);
  const [exitingIds, setExitingIds] = React.useState<Set<AlertStackItem['id']>>(() => new Set());
  const exitTimersRef = React.useRef<Map<AlertStackItem['id'], ReturnType<typeof setTimeout>>>(
    new Map(),
  );

  const activeItems = isControlled ? items : internalItems;

  React.useEffect(() => {
    const timers = exitTimersRef.current;
    return () => {
      timers.forEach((timer) => clearTimeout(timer));
      timers.clear();
    };
  }, []);

  React.useEffect(() => {
    if (!isControlled) return;
    const activeSet = new Set(items.map((item) => item.id));
    exitTimersRef.current.forEach((timer, id) => {
      if (!activeSet.has(id)) {
        clearTimeout(timer);
        exitTimersRef.current.delete(id);
      }
    });
    setExitingIds((prev) => {
      let changed = false;
      const next = new Set<AlertStackItem['id']>();
      prev.forEach((id) => {
        if (activeSet.has(id)) {
          next.add(id);
        } else {
          changed = true;
        }
      });
      return changed ? next : prev;
    });
  }, [isControlled, items]);

  const finalizeDismiss = React.useCallback(
    (id: AlertStackItem['id']) => {
      exitTimersRef.current.delete(id);
      setExitingIds((prev) => {
        if (!prev.has(id)) return prev;
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
      if (!isControlled) {
        setInternalItems((prev) => prev.filter((item) => item.id !== id));
      }
      onDismiss?.(id);
    },
    [isControlled, onDismiss],
  );

  const handleDismiss = React.useCallback(
    (id: AlertStackItem['id']) => {
      if (exitingIds.has(id) || exitTimersRef.current.has(id)) {
        return;
      }

      if (prefersReducedMotion()) {
        finalizeDismiss(id);
        return;
      }

      setExitingIds((prev) => {
        const next = new Set(prev);
        next.add(id);
        return next;
      });

      const timer = setTimeout(() => {
        finalizeDismiss(id);
      }, EXIT_DURATION_MS);
      exitTimersRef.current.set(id, timer);
    },
    [exitingIds, finalizeDismiss],
  );

  if (activeItems.length === 0) {
    if (hideEmptyState) {
      return null;
    }
    return (
      <div className={cn('flex w-full max-w-sm flex-col gap-3', className)}>
        <p className="wm-empty-enter rounded-2xl border border-dashed border-border py-10 text-center text-sm text-muted-foreground">
          {emptyMessage}
        </p>
      </div>
    );
  }

  return (
    <div className={cn('flex w-full max-w-sm flex-col gap-3', className)}>
      {activeItems.map((item) => (
        <AlertCard
          key={item.id}
          variant={item.variant}
          title={item.title}
          body={item.body}
          exiting={exitingIds.has(item.id)}
          onDismiss={() => handleDismiss(item.id)}
        />
      ))}
    </div>
  );
}
