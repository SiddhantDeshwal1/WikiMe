'use client';

import * as React from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { X } from 'lucide-react';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { cn } from '@/lib/utils';

export type ModalCardProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: React.ReactNode;
  notice?: React.ReactNode;
  footer: React.ReactNode;
};

export type ModalCardFeatureProps = {
  icon: React.ReactNode;
  title: string;
  children: React.ReactNode;
};

/** Reusable dark card dialog composed with MotionDialog for consistent motion and focus handling. */
export function ModalCard({
  open,
  onOpenChange,
  title,
  description,
  children,
  notice,
  footer,
}: ModalCardProps) {
  const descriptionId = React.useId();

  return (
    <MotionDialog
      open={open}
      onOpenChange={onOpenChange}
      title={title}
      descriptionId={description ? descriptionId : undefined}
    >
      <div className="fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 z-50 w-[calc(100vw-2rem)] max-w-[448px] max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-[2.5rem] bg-neutral-900 p-6 sm:p-8 text-white shadow-2xl focus:outline-none">
        <div className="mb-6 sm:mb-8 border-b border-neutral-800 pb-4">
          <div className="grid grid-cols-[2.25rem_minmax(0,1fr)_2.25rem] items-start gap-2">
            <div aria-hidden="true" className="h-9 w-9" />
            <div className="min-w-0">
              <h2 className="text-center text-2xl font-semibold leading-tight text-white break-words sm:text-3xl">
                {title}
              </h2>
              {description ? (
                <p
                  id={descriptionId}
                  className="mt-2 text-center text-sm leading-relaxed text-neutral-400 break-words"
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

        <div className="mb-8 space-y-6">{children}</div>

        <div className="mb-6 h-px bg-neutral-800" />

        {notice ? (
          <div className="mb-6 text-center text-sm leading-relaxed text-neutral-400 break-words [&_a]:text-white [&_a]:underline [&_a]:underline-offset-4 [&_a:hover]:text-neutral-200 [&_a]:focus-visible:outline-none [&_a]:focus-visible:ring-2 [&_a]:focus-visible:ring-blue-500 [&_a]:rounded-sm">
            {notice}
          </div>
        ) : null}

        <div className="flex flex-col gap-3">{footer}</div>
      </div>
    </MotionDialog>
  );
}

/** Feature row displayed inside ModalCard body with a 56px accent icon tile. */
export function ModalCardFeature({ icon, title, children }: ModalCardFeatureProps) {
  return (
    <div className="flex items-start gap-4">
      <div
        aria-hidden="true"
        className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-blue-600 text-white [&>svg]:h-7 [&>svg]:w-7"
      >
        {icon}
      </div>
      <div className="min-w-0 pt-1">
        <h3 className="mb-1 text-lg font-semibold leading-snug text-white break-words">{title}</h3>
        <div className="text-sm leading-relaxed text-neutral-400 break-words">{children}</div>
      </div>
    </div>
  );
}

/** Primary pill action button for ModalCard footers. */
export const ModalCardPrimaryButton = React.forwardRef<
  HTMLButtonElement,
  React.ButtonHTMLAttributes<HTMLButtonElement>
>(({ className, type, ...props }, ref) => (
  <button
    ref={ref}
    type={type ?? 'button'}
    className={cn(
      'w-full rounded-full bg-blue-600 px-8 py-4 text-base font-semibold text-white transition-colors motion-reduce:transition-none hover:bg-blue-700 active:bg-blue-800 disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer',
      className,
    )}
    {...props}
  />
));
ModalCardPrimaryButton.displayName = 'ModalCardPrimaryButton';

/** Secondary text-style pill button for ModalCard footers. */
export const ModalCardSecondaryButton = React.forwardRef<
  HTMLButtonElement,
  React.ButtonHTMLAttributes<HTMLButtonElement>
>(({ className, type, ...props }, ref) => (
  <button
    ref={ref}
    type={type ?? 'button'}
    className={cn(
      'w-full rounded-full py-3 text-base font-medium text-white transition-colors motion-reduce:transition-none hover:text-neutral-300 disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer',
      className,
    )}
    {...props}
  />
));
ModalCardSecondaryButton.displayName = 'ModalCardSecondaryButton';
