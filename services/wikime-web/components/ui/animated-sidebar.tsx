'use client';

import * as React from 'react';
import Link from 'next/link';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { PanelLeft, X } from 'lucide-react';
import { cn } from '@/lib/utils';
import { EASE_DRAWER, SPRING_PRESS } from './animated-sidebar-utils/ease';
import { SharedLayoutBg } from './animated-sidebar-utils/shared-layout-bg';

const SIDEBAR_WIDTH_EXPANDED = 264;
const SIDEBAR_WIDTH_COLLAPSED = 64;
const MOBILE_MEDIA_QUERY = '(max-width: 767px)';

const focusRingClass =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

export interface AnimatedSidebarContextValue {
  state: 'expanded' | 'collapsed';
  open: boolean;
  setOpen: (value: boolean | ((prev: boolean) => boolean)) => void;
  openMobile: boolean;
  setOpenMobile: (value: boolean | ((prev: boolean) => boolean)) => void;
  isMobile: boolean;
  toggleSidebar: () => void;
}

const AnimatedSidebarContext = React.createContext<AnimatedSidebarContextValue | null>(null);
const SidebarCollapsibleContext = React.createContext<'icon' | 'offcanvas' | 'none'>('icon');

export function useAnimatedSidebar(): AnimatedSidebarContextValue {
  const ctx = React.useContext(AnimatedSidebarContext);
  if (!ctx) {
    throw new Error('useAnimatedSidebar must be used within an AnimatedSidebarProvider');
  }
  return ctx;
}

export interface AnimatedSidebarProviderProps {
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
  children: React.ReactNode;
}

export function AnimatedSidebarProvider({
  defaultOpen = true,
  open: openProp,
  onOpenChange,
  className,
  children,
}: AnimatedSidebarProviderProps) {
  const [internalOpen, setInternalOpen] = React.useState(defaultOpen);
  const [openMobile, setOpenMobile] = React.useState(false);
  const [isMobile, setIsMobile] = React.useState(false);

  const open = openProp ?? internalOpen;

  const setOpen = React.useCallback(
    (value: boolean | ((prev: boolean) => boolean)) => {
      const next = typeof value === 'function' ? value(open) : value;
      if (onOpenChange) {
        onOpenChange(next);
      } else {
        setInternalOpen(next);
      }
    },
    [onOpenChange, open],
  );

  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return;
    }
    const mql = window.matchMedia(MOBILE_MEDIA_QUERY);
    const update = () => {
      setIsMobile(mql.matches);
      if (!mql.matches) {
        setOpenMobile(false);
      }
    };
    update();
    mql.addEventListener('change', update);
    return () => mql.removeEventListener('change', update);
  }, []);

  const toggleSidebar = React.useCallback(() => {
    if (isMobile) {
      setOpenMobile((prev) => !prev);
    } else {
      setOpen((prev) => !prev);
    }
  }, [isMobile, setOpen]);

  const contextValue = React.useMemo<AnimatedSidebarContextValue>(
    () => ({
      state: open ? 'expanded' : 'collapsed',
      open,
      setOpen,
      openMobile,
      setOpenMobile,
      isMobile,
      toggleSidebar,
    }),
    [open, setOpen, openMobile, isMobile, toggleSidebar],
  );

  return (
    <AnimatedSidebarContext.Provider value={contextValue}>
      <div
        data-slot="sidebar-wrapper"
        data-state={contextValue.state}
        className={cn(
          'group/sidebar-wrapper flex min-h-full w-full font-sans bg-[var(--background)] text-[var(--foreground)]',
          className,
        )}
      >
        {children}
      </div>
    </AnimatedSidebarContext.Provider>
  );
}

export interface AnimatedSidebarProps {
  side?: 'left' | 'right';
  collapsible?: 'icon' | 'offcanvas' | 'none';
  ariaLabel?: string;
  className?: string;
  children: React.ReactNode;
}

export function AnimatedSidebar({
  side = 'left',
  collapsible = 'icon',
  ariaLabel = 'Sidebar navigation',
  className,
  children,
}: AnimatedSidebarProps) {
  const { open, setOpen, openMobile, setOpenMobile, isMobile, state } = useAnimatedSidebar();
  const shouldReduceMotion = useReducedMotion();

  React.useEffect(() => {
    if (!openMobile) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenMobile(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [openMobile, setOpenMobile]);

  const isNonCollapsible = collapsible === 'none';
  const isCollapsed = !isNonCollapsible && collapsible === 'icon' && !open;
  const targetWidth = isNonCollapsible
    ? SIDEBAR_WIDTH_EXPANDED
    : collapsible === 'offcanvas' && !open
      ? 0
      : isCollapsed
        ? SIDEBAR_WIDTH_COLLAPSED
        : SIDEBAR_WIDTH_EXPANDED;

  const drawerTransition = shouldReduceMotion
    ? { duration: 0.01 }
    : { duration: 0.24, ease: EASE_DRAWER };

  return (
    <SidebarCollapsibleContext.Provider value={collapsible}>
      <motion.aside
        aria-label={ariaLabel}
        data-slot="sidebar"
        data-state={isNonCollapsible ? 'expanded' : state}
        data-collapsible={
          isNonCollapsible
            ? 'none'
            : isCollapsed
              ? 'icon'
              : collapsible === 'offcanvas' && !open
                ? 'offcanvas'
                : ''
        }
        data-side={side}
        initial={false}
        animate={{ width: targetWidth }}
        transition={drawerTransition}
        onClick={(event) => {
          if (!isMobile && isCollapsed && event.target === event.currentTarget) {
            setOpen(true);
          }
        }}
        className={cn(
          'relative hidden md:flex h-full shrink-0 flex-col bg-[#000000] text-[var(--text-primary)] select-none overflow-hidden',
          side === 'left' ? 'border-r border-[var(--border)]' : 'border-l border-[var(--border)]',
          isCollapsed && 'cursor-pointer',
          className,
        )}
      >
        <div
          className="flex h-full min-h-0 flex-col"
          style={{ width: isCollapsed ? SIDEBAR_WIDTH_COLLAPSED : SIDEBAR_WIDTH_EXPANDED }}
        >
          {children}
        </div>
      </motion.aside>

      <AnimatePresence>
        {openMobile ? (
          <div className="fixed inset-0 z-50 md:hidden">
            <motion.div
              aria-hidden="true"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: shouldReduceMotion ? 0.01 : 0.18 }}
              onClick={() => setOpenMobile(false)}
              className="fixed inset-0 bg-black/60 backdrop-blur-[1px]"
            />
            <motion.aside
              role="dialog"
              aria-modal="true"
              aria-label={ariaLabel}
              data-slot="sidebar-mobile"
              initial={shouldReduceMotion ? false : { x: side === 'left' ? '-100%' : '100%' }}
              animate={{ x: 0 }}
              exit={shouldReduceMotion ? { opacity: 0 } : { x: side === 'left' ? '-100%' : '100%' }}
              transition={drawerTransition}
              className={cn(
                'fixed inset-y-0 z-50 flex h-full w-[272px] max-w-[85vw] flex-col bg-[#000000] text-[var(--text-primary)] shadow-xl select-none',
                side === 'left'
                  ? 'left-0 border-r border-[var(--border)]'
                  : 'right-0 border-l border-[var(--border)]',
                className,
              )}
            >
              {children}
            </motion.aside>
          </div>
        ) : null}
      </AnimatePresence>
    </SidebarCollapsibleContext.Provider>
  );
}

export function AnimatedSidebarHeader({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-slot="sidebar-header"
      className={cn('flex flex-col gap-2 border-b border-[var(--border)] p-3 shrink-0', className)}
      {...props}
    />
  );
}

export function AnimatedSidebarContent({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-slot="sidebar-content"
      className={cn(
        'flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto overflow-x-hidden p-2',
        className,
      )}
      {...props}
    />
  );
}

export function AnimatedSidebarFooter({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-slot="sidebar-footer"
      className={cn(
        'mt-auto flex flex-col gap-2 border-t border-[var(--border)] p-3 shrink-0',
        className,
      )}
      {...props}
    />
  );
}

export function AnimatedSidebarInset({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-slot="sidebar-inset"
      className={cn(
        'relative flex min-w-0 flex-1 flex-col bg-[var(--background)] text-[var(--foreground)]',
        className,
      )}
      {...props}
    />
  );
}

export interface AnimatedSidebarTriggerProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  label?: string;
}

export function AnimatedSidebarTrigger({
  className,
  onClick,
  label = 'Toggle settings sidebar',
  children,
  ...props
}: AnimatedSidebarTriggerProps) {
  const { toggleSidebar, open, openMobile, isMobile } = useAnimatedSidebar();

  return (
    <button
      type="button"
      data-slot="sidebar-trigger"
      aria-label={label}
      aria-expanded={isMobile ? openMobile : open}
      onClick={(event) => {
        onClick?.(event);
        if (!event.defaultPrevented) {
          toggleSidebar();
        }
      }}
      className={cn(
        'inline-flex h-8 w-8 items-center justify-center rounded-lg border border-transparent text-[var(--text-secondary)] hover:bg-[var(--muted)] hover:text-[var(--text-primary)] cursor-pointer transition-[color,background-color] duration-150 motion-reduce:transition-none',
        focusRingClass,
        className,
      )}
      {...props}
    >
      {children ?? <PanelLeft className="h-4 w-4" strokeWidth={2} aria-hidden="true" />}
    </button>
  );
}

export interface AnimatedSidebarCloseProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  label?: string;
}

export function AnimatedSidebarClose({
  className,
  onClick,
  label = 'Close settings sidebar',
  children,
  ...props
}: AnimatedSidebarCloseProps) {
  const { setOpenMobile } = useAnimatedSidebar();

  return (
    <button
      type="button"
      data-slot="sidebar-close"
      aria-label={label}
      onClick={(event) => {
        onClick?.(event);
        if (!event.defaultPrevented) {
          setOpenMobile(false);
        }
      }}
      className={cn(
        'inline-flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-secondary)] hover:bg-[var(--muted)] hover:text-[var(--text-primary)] cursor-pointer transition-[color,background-color] duration-150 motion-reduce:transition-none md:hidden',
        focusRingClass,
        className,
      )}
      {...props}
    >
      {children ?? <X className="h-4 w-4" strokeWidth={2} aria-hidden="true" />}
    </button>
  );
}

export function AnimatedSidebarRail({
  className,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  const { open, toggleSidebar } = useAnimatedSidebar();
  const collapsible = React.useContext(SidebarCollapsibleContext);

  if (collapsible === 'none') {
    return null;
  }

  return (
    <button
      type="button"
      data-slot="sidebar-rail"
      aria-label={open ? 'Collapse settings sidebar' : 'Expand settings sidebar'}
      title={open ? 'Collapse sidebar' : 'Expand sidebar'}
      onClick={toggleSidebar}
      className={cn(
        'hidden md:flex absolute inset-y-0 -right-1.5 z-20 w-3 cursor-ew-resize items-center justify-center bg-transparent transition-colors after:block after:h-full after:w-[2px] after:bg-transparent hover:after:bg-[var(--border-strong)]',
        focusRingClass,
        className,
      )}
      {...props}
    />
  );
}

interface MenuHoverContextValue {
  hoveredId: string | null;
  setHoveredId: (id: string | null) => void;
  layoutId: string;
}

const MenuHoverContext = React.createContext<MenuHoverContextValue | null>(null);

export function AnimatedSidebarMenu({
  className,
  children,
  ...props
}: React.HTMLAttributes<HTMLUListElement>) {
  const [hoveredId, setHoveredId] = React.useState<string | null>(null);
  const layoutId = React.useId();

  const value = React.useMemo(() => ({ hoveredId, setHoveredId, layoutId }), [hoveredId, layoutId]);

  return (
    <MenuHoverContext.Provider value={value}>
      <ul
        data-slot="sidebar-menu"
        onMouseLeave={() => setHoveredId(null)}
        className={cn('flex w-full min-w-0 flex-col gap-1', className)}
        {...props}
      >
        {children}
      </ul>
    </MenuHoverContext.Provider>
  );
}

export function AnimatedSidebarMenuItem({
  className,
  ...props
}: React.HTMLAttributes<HTMLLIElement>) {
  return (
    <li
      data-slot="sidebar-menu-item"
      className={cn('group/menu-item relative', className)}
      {...props}
    />
  );
}

export interface AnimatedSidebarMenuButtonProps {
  href?: string;
  isActive?: boolean;
  tooltip?: string;
  icon?: React.ReactNode;
  expandOnCollapsedClick?: boolean;
  onClick?: React.MouseEventHandler<HTMLElement>;
  className?: string;
  children: React.ReactNode;
}

export function AnimatedSidebarMenuButton({
  href,
  isActive = false,
  tooltip,
  icon,
  expandOnCollapsedClick = true,
  onClick,
  className,
  children,
}: AnimatedSidebarMenuButtonProps) {
  const { open, setOpen, isMobile, setOpenMobile } = useAnimatedSidebar();
  const collapsible = React.useContext(SidebarCollapsibleContext);
  const hoverCtx = React.useContext(MenuHoverContext);
  const itemId = React.useId();
  const shouldReduceMotion = useReducedMotion();

  const isCollapsed = collapsible !== 'none' && !isMobile && !open;
  const isHovered = hoverCtx?.hoveredId === itemId;

  const handleInteractionClick: React.MouseEventHandler<HTMLElement> = (event) => {
    onClick?.(event);
    if (isMobile) {
      setOpenMobile(false);
    } else if (collapsible !== 'none' && !open && expandOnCollapsedClick) {
      setOpen(true);
    }
  };

  const sharedClasses = cn(
    'relative flex w-full items-center rounded-lg px-2.5 py-2 text-sm font-medium transition-colors duration-150 motion-reduce:transition-none cursor-pointer',
    isCollapsed ? 'justify-center px-2' : 'gap-2.5',
    isActive
      ? 'text-[var(--text-primary)]'
      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
    focusRingClass,
    className,
  );

  const innerContent = (
    <>
      {hoverCtx ? (
        <>
          <SharedLayoutBg
            show={Boolean(isHovered && !isActive)}
            layoutId={`${hoverCtx.layoutId}-hover`}
            className="bg-[var(--gx-pill,var(--muted))]/80"
          />
          <SharedLayoutBg
            show={Boolean(isActive)}
            layoutId={`${hoverCtx.layoutId}-active`}
            className="bg-[var(--gx-active-row,var(--bg-raised))] border border-[var(--border-strong)]"
          />
        </>
      ) : null}
      <motion.span
        whileTap={shouldReduceMotion ? undefined : { scale: 0.985 }}
        transition={SPRING_PRESS}
        className={cn(
          'relative z-10 flex w-full items-center [&_svg]:size-5 [&_svg]:shrink-0',
          isCollapsed ? 'justify-center' : 'gap-2.5 min-w-0',
        )}
      >
        {icon}
        {icon ? (
          <span className={cn('truncate', isCollapsed && 'sr-only')}>{children}</span>
        ) : (
          children
        )}
      </motion.span>
    </>
  );

  const hoverHandlers = {
    onMouseEnter: () => hoverCtx?.setHoveredId(itemId),
    onFocus: () => hoverCtx?.setHoveredId(itemId),
    onBlur: () => {
      if (hoverCtx?.hoveredId === itemId) {
        hoverCtx.setHoveredId(null);
      }
    },
  };

  if (href && href.startsWith('/')) {
    return (
      <Link
        href={href}
        prefetch={true}
        aria-label={isCollapsed ? tooltip : undefined}
        title={isCollapsed ? tooltip : undefined}
        aria-current={isActive ? 'page' : undefined}
        data-active={isActive ? 'true' : 'false'}
        onClick={handleInteractionClick}
        className={sharedClasses}
        {...hoverHandlers}
      >
        {innerContent}
      </Link>
    );
  }

  if (href) {
    return (
      <a
        href={href}
        aria-label={isCollapsed ? tooltip : undefined}
        title={isCollapsed ? tooltip : undefined}
        aria-current={isActive ? 'page' : undefined}
        data-active={isActive ? 'true' : 'false'}
        onClick={handleInteractionClick}
        className={sharedClasses}
        {...hoverHandlers}
      >
        {innerContent}
      </a>
    );
  }

  return (
    <button
      type="button"
      aria-label={isCollapsed ? tooltip : undefined}
      title={isCollapsed ? tooltip : undefined}
      aria-current={isActive ? 'page' : undefined}
      data-active={isActive ? 'true' : 'false'}
      onClick={handleInteractionClick}
      className={sharedClasses}
      {...hoverHandlers}
    >
      {innerContent}
    </button>
  );
}
