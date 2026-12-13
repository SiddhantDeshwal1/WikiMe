'use client';

import * as React from 'react';
import { cn } from '@/lib/utils';

type ImageLoadingStatus = 'idle' | 'loading' | 'loaded' | 'error';

interface AvatarContextValue {
  status: ImageLoadingStatus;
  setStatus: (status: ImageLoadingStatus) => void;
}

const AvatarContext = React.createContext<AvatarContextValue | null>(null);

function useAvatarContext(): AvatarContextValue | null {
  return React.useContext(AvatarContext);
}

export type AvatarProps = React.ComponentPropsWithoutRef<'span'>;

export const Avatar = React.forwardRef<HTMLSpanElement, AvatarProps>(function Avatar(
  { className, children, ...props },
  ref,
) {
  const [status, setStatus] = React.useState<ImageLoadingStatus>('idle');

  const value = React.useMemo<AvatarContextValue>(() => ({ status, setStatus }), [status]);

  return (
    <AvatarContext.Provider value={value}>
      <span
        ref={ref}
        data-slot="avatar"
        className={cn(
          'relative flex size-8 shrink-0 overflow-hidden rounded-full select-none',
          className,
        )}
        {...props}
      >
        {children}
      </span>
    </AvatarContext.Provider>
  );
});

export type AvatarImageProps = React.ComponentPropsWithoutRef<'img'>;

export const AvatarImage = React.forwardRef<HTMLImageElement, AvatarImageProps>(
  function AvatarImage({ className, src, alt = '', onLoad, onError, ...props }, ref) {
    const context = useAvatarContext();
    const imgRef = React.useRef<HTMLImageElement | null>(null);
    const hasSrc = typeof src === 'string' ? src.trim().length > 0 : Boolean(src);

    const assignRef = React.useCallback(
      (node: HTMLImageElement | null) => {
        imgRef.current = node;
        if (typeof ref === 'function') {
          ref(node);
        } else if (ref) {
          ref.current = node;
        }
      },
      [ref],
    );

    React.useLayoutEffect(() => {
      if (!context) return;
      if (!hasSrc) {
        context.setStatus('error');
        return;
      }

      const img = imgRef.current;
      if (img && img.complete) {
        context.setStatus(img.naturalWidth > 0 ? 'loaded' : 'error');
      } else {
        context.setStatus('loading');
      }
    }, [context, hasSrc, src]);

    if (!hasSrc || context?.status === 'error') {
      return null;
    }

    return (
      // eslint-disable-next-line @next/next/no-img-element -- AvatarImage supports arbitrary URLs with client fallback coordination
      <img
        ref={assignRef}
        data-slot="avatar-image"
        src={src}
        alt={alt}
        onLoad={(event) => {
          if (event.currentTarget.naturalWidth > 0) {
            context?.setStatus('loaded');
          } else {
            context?.setStatus('error');
          }
          onLoad?.(event);
        }}
        onError={(event) => {
          context?.setStatus('error');
          onError?.(event);
        }}
        className={cn(
          'aspect-square size-full object-cover',
          context && context.status !== 'loaded' && 'opacity-0',
          className,
        )}
        {...props}
      />
    );
  },
);

export interface AvatarFallbackProps extends React.ComponentPropsWithoutRef<'span'> {
  delayMs?: number;
}

export const AvatarFallback = React.forwardRef<HTMLSpanElement, AvatarFallbackProps>(
  function AvatarFallback({ className, delayMs, children, ...props }, ref) {
    const context = useAvatarContext();
    const [canRender, setCanRender] = React.useState(delayMs === undefined || delayMs <= 0);

    React.useEffect(() => {
      if (delayMs === undefined || delayMs <= 0) {
        setCanRender(true);
        return undefined;
      }
      setCanRender(false);
      const timer = window.setTimeout(() => setCanRender(true), delayMs);
      return () => window.clearTimeout(timer);
    }, [delayMs]);

    if (!canRender || context?.status === 'loaded') {
      return null;
    }

    return (
      <span
        ref={ref}
        data-slot="avatar-fallback"
        className={cn(
          'flex size-full items-center justify-center rounded-full bg-muted text-xs font-medium text-foreground select-none',
          className,
        )}
        {...props}
      >
        {children}
      </span>
    );
  },
);
