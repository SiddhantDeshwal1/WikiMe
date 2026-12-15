'use client';

import * as React from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { X } from 'lucide-react';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { cn } from '@/lib/utils';

export type ModalCardSize = 'default' | 'wide';

export type ModalCardProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  size?: ModalCardSize;
  compact?: boolean;
  children: React.ReactNode;
  notice?: React.ReactNode;
  footer: React.ReactNode;
};

export type ModalCardFeatureProps = {
  icon: React.ReactNode;
  title: string;
  children: React.ReactNode;
  className?: string;
};

interface ModalCardContextValue {
  size: ModalCardSize;
  compact: boolean;
}

const ModalCardContext = React.createContext<ModalCardContextValue>({
  size: 'default',
  compact: false,
});

/** Reusable dark card dialog composed with MotionDialog for consistent motion and focus handling. */
export function ModalCard({
  open,
  onOpenChange,
  title,
  description,
  size = 'default',
  compact = false,
  children,
  notice,
  footer,
}: ModalCardProps) {
  const descriptionId = React.useId();
  const contextValue = React.useMemo(() => ({ size, compact }), [size, compact]);

  return (
    <ModalCardContext.Provider value={contextValue}>
      <MotionDialog
        open={open}
        onOpenChange={onOpenChange}
        title={title}
        descriptionId={description ? descriptionId : undefined}
      >
        <div
          data-modal-size={size}
          data-modal-compact={compact ? 'true' : 'false'}
          className={cn(
            'fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 z-50 max-h-[calc(100dvh-2rem)] overflow-y-auto bg-neutral-900 text-white shadow-2xl focus:outline-none font-sans',
            size === 'wide'
              ? 'w-[calc(100vw-32px)] max-w-[720px] rounded-[2rem]'
              : 'w-[calc(100vw-2rem)] max-w-[448px] rounded-[2.5rem]',
            compact ? 'p-5 sm:p-6' : 'p-6 sm:p-8',
          )}
        >
          <div
            className={cn(
              'border-b border-neutral-800',
              compact ? 'mb-4 pb-3' : 'mb-6 sm:mb-8 pb-4',
            )}
          >
            <div className="grid grid-cols-[2.25rem_minmax(0,1fr)_2.25rem] items-start gap-2">
              <div aria-hidden="true" className="h-9 w-9" />
              <div className="min-w-0">
                <h2
                  className={cn(
                    'text-center font-semibold leading-tight text-white break-words',
                    compact ? 'text-xl sm:text-2xl' : 'text-2xl sm:text-3xl',
                  )}
                >
                  {title}
                </h2>
                {description ? (
                  <p
                    id={descriptionId}
                    className={cn(
                      'text-center text-sm leading-relaxed text-neutral-400 break-words',
                      compact ? 'mt-1.5' : 'mt-2',
                    )}
                  >
                    {description}
                  </p>
                ) : null}
              </div>
              <Dialog.Close asChild>
                <button
                  type="button"
                  aria-label="Close dialog"
                  className="flex h-9 w-9 items-center justify-center rounded-full text-neutral-400 transition-colors motion-reduce:transition-none hover:bg-neutral-800 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer"
                >
                  <X className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
                </button>
              </Dialog.Close>
            </div>
          </div>

          <div className={compact ? 'mb-4 space-y-3.5' : 'mb-8 space-y-6'}>{children}</div>

          <div className={cn('h-px bg-neutral-800', compact ? 'mb-4' : 'mb-6')} />

          {notice ? (
            <div
              className={cn(
                'text-center text-sm leading-relaxed text-neutral-400 break-words [&_a]:text-white [&_a]:underline [&_a]:underline-offset-4 [&_a:hover]:text-neutral-200 [&_a]:focus-visible:outline-none [&_a]:focus-visible:ring-2 [&_a]:focus-visible:ring-blue-500 [&_a]:rounded-sm',
                compact ? 'mb-4 text-xs sm:text-sm' : 'mb-6',
              )}
            >
              {notice}
            </div>
          ) : null}

          <div
            className={cn(
              compact || size === 'wide'
                ? 'flex flex-col gap-2.5 sm:flex-row-reverse sm:items-center sm:justify-start'
                : 'flex flex-col gap-3',
            )}
          >
            {footer}
          </div>
        </div>
      </MotionDialog>
    </ModalCardContext.Provider>
  );
}

/** Feature row displayed inside ModalCard body with an accent icon tile. */
export function ModalCardFeature({ icon, title, children, className }: ModalCardFeatureProps) {
  const { compact } = React.useContext(ModalCardContext);

  return (
    <div className={cn('flex items-start', compact ? 'gap-3' : 'gap-4', className)}>
      <div
        aria-hidden="true"
        className={cn(
          'flex shrink-0 items-center justify-center bg-blue-600 text-white',
          compact
            ? 'h-11 w-11 rounded-xl [&>svg]:h-5 [&>svg]:w-5'
            : 'h-14 w-14 rounded-2xl [&>svg]:h-7 [&>svg]:w-7',
        )}
      >
        {icon}
      </div>
      <div className={cn('min-w-0', compact ? 'pt-0.5' : 'pt-1')}>
        <h3
          className={cn(
            'font-semibold leading-snug text-white break-words',
            compact ? 'mb-0.5 text-base' : 'mb-1 text-lg',
          )}
        >
          {title}
        </h3>
        <div
          className={cn(
            'leading-relaxed text-neutral-400 break-words',
            compact ? 'text-xs sm:text-sm' : 'text-sm',
          )}
        >
          {children}
        </div>
      </div>
    </div>
  );
}

/** Primary pill action button for ModalCard footers. */
export const ModalCardPrimaryButton = React.forwardRef<
  HTMLButtonElement,
  React.ButtonHTMLAttributes<HTMLButtonElement>
>(({ className, type, ...props }, ref) => {
  const { compact } = React.useContext(ModalCardContext);

  return (
    <button
      ref={ref}
      type={type ?? 'button'}
      className={cn(
        'rounded-full bg-blue-600 font-semibold text-white transition-colors motion-reduce:transition-none hover:bg-blue-700 active:bg-blue-800 disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer',
        compact
          ? 'w-full sm:w-auto min-h-[44px] px-6 py-2.5 text-sm'
          : 'w-full px-8 py-4 text-base',
        className,
      )}
      {...props}
    />
  );
});
ModalCardPrimaryButton.displayName = 'ModalCardPrimaryButton';

/** Secondary text-style pill button for ModalCard footers. */
export const ModalCardSecondaryButton = React.forwardRef<
  HTMLButtonElement,
  React.ButtonHTMLAttributes<HTMLButtonElement>
>(({ className, type, ...props }, ref) => {
  const { compact } = React.useContext(ModalCardContext);

  return (
    <button
      ref={ref}
      type={type ?? 'button'}
      className={cn(
        'rounded-full font-medium text-white transition-colors motion-reduce:transition-none hover:text-neutral-300 disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer',
        compact ? 'w-full sm:w-auto min-h-[44px] px-5 py-2.5 text-sm' : 'w-full py-3 text-base',
        className,
      )}
      {...props}
    />
  );
});
ModalCardSecondaryButton.displayName = 'ModalCardSecondaryButton';
