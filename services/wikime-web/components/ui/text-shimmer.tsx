import type { ReactNode } from 'react';
import { cn } from '@/lib/utils';

export function ShimmerText({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span
      data-slot="shimmer-text"
      className={cn(
        'wm-text-shimmer inline-block bg-gradient-to-r from-[#9ea4b2] via-[#eef0f3] to-[#9ea4b2] bg-[length:200%_100%] bg-clip-text text-transparent motion-reduce:animate-none motion-reduce:bg-none motion-reduce:text-[#eef0f3]',
        className,
      )}
    >
      {children}
    </span>
  );
}
