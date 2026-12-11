'use client';

import { cloneElement, useRef, type ReactElement, type ReactNode } from 'react';
import * as Dialog from '@radix-ui/react-dialog';

/** Radix owns presence, focus, scroll locking and interruptible exit animations. */
export function MotionDialog({
  open,
  onOpenChange,
  title,
  descriptionId,
  children,
  side = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  descriptionId?: string;
  children: ReactElement<{ children?: ReactNode; className?: string }>;
  side?: boolean;
}) {
  const trigger = useRef<HTMLElement | null>(null);
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="wm-backdrop fixed inset-0 z-40 bg-black/60" />
        <Dialog.Content
          asChild
          aria-describedby={descriptionId}
          onOpenAutoFocus={() => {
            trigger.current = document.activeElement as HTMLElement;
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            if (trigger.current?.isConnected) trigger.current.focus();
          }}
        >
          {cloneElement(children, {
            className: `${children.props.className ?? ''} ${side ? 'wm-drawer' : 'wm-dialog'}`,
            children: (
              <>
                <Dialog.Title className="sr-only">{title}</Dialog.Title>
                {children.props.children}
              </>
            ),
          })}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
