import type { HTMLAttributes } from 'react';
import { Slot } from '@radix-ui/react-slot';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn } from '@/lib/utils';

const badgeVariants = cva(
  'inline-flex shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium leading-tight tracking-tight transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring,#7ca6f8)] [&>svg]:pointer-events-none [&>svg]:size-3',
  {
    variants: {
      variant: {
        default:
          'border-transparent bg-[var(--btn-primary-bg,#ededed)] text-[var(--btn-primary-ink,#141415)]',
        secondary:
          'border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] text-[var(--text-secondary,#a1a1a6)]',
        outline:
          'border-[var(--border-strong,rgba(237,237,237,0.14))] bg-transparent text-[var(--text-primary,#ededed)]',
        destructive:
          'border-[var(--semantic-negative-border,rgba(229,72,77,0.28))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.12))] text-[var(--semantic-negative-text,#f2a2a5)]',
      },
    },
    defaultVariants: {
      variant: 'default',
    },
  },
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {
  asChild?: boolean;
}

export function Badge({ className, variant, asChild = false, ...props }: BadgeProps) {
  const Comp = asChild ? Slot : 'span';

  return (
    <Comp data-slot="badge" className={cn(badgeVariants({ variant }), className)} {...props} />
  );
}

export { badgeVariants };
