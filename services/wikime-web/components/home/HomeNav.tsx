'use client';

import Link from 'next/link';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { cn } from '@/lib/utils';
import { HOME_NAV_ITEMS, type HomeSectionId } from './homeConfig';

export interface HomeNavProps {
  activeSection: HomeSectionId;
  onSelectSection?: (section: HomeSectionId) => void;
  isAuthenticated: boolean;
  workspaceLabel?: string | null;
}

const FOCUS_RING_CLASS =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]';

export function HomeNav({
  activeSection,
  onSelectSection,
  isAuthenticated,
  workspaceLabel,
}: HomeNavProps) {
  const trimmedWorkspace = workspaceLabel?.trim() || null;

  return (
    <header className="wm-home-in-nav sticky top-0 z-40 w-full border-b border-[#121212]/[0.06] bg-[#fbfaf7]/95 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1272px] flex-wrap items-center justify-between gap-x-4 gap-y-2.5 px-4 py-3 sm:px-6 md:h-[72px] md:flex-nowrap md:py-0 lg:px-8">
        <Link
          href="/"
          className={cn(
            'order-1 inline-flex min-h-[44px] shrink-0 items-center gap-2 rounded-full px-1.5 text-[#121212] transition-opacity hover:opacity-80 md:min-h-[40px]',
            FOCUS_RING_CLASS,
          )}
        >
          <WikiMeMark size={20} className="text-[#121212]" />
          <span className="text-[16px] font-semibold tracking-[-0.025em]">WikiMe</span>
        </Link>

        <nav
          aria-label="Primary"
          className="order-3 flex w-full min-w-0 max-w-full basis-full justify-start md:order-2 md:w-auto md:basis-auto md:justify-center"
        >
          <div className="flex w-full items-center gap-1 overflow-x-auto rounded-full bg-[#fbfaf7] p-1 shadow-[inset_0_0_0_1px_#ebe9e4,0_1px_2px_rgba(0,0,0,0.03)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden md:w-auto">
            {HOME_NAV_ITEMS.map((item) => {
              const isActive = item.id === activeSection;
              return (
                <a
                  key={item.id}
                  href={item.href}
                  aria-current={isActive ? 'true' : undefined}
                  onClick={() => onSelectSection?.(item.id)}
                  className={cn(
                    'inline-flex min-h-[44px] shrink-0 items-center justify-center whitespace-nowrap rounded-full px-3.5 py-2 text-[13px] font-medium transition-all duration-150 md:min-h-[34px] md:px-4 md:py-1.5',
                    FOCUS_RING_CLASS,
                    isActive
                      ? 'bg-white text-[#121212] shadow-[0_1px_2px_rgba(0,0,0,0.06),0_4px_10px_-4px_rgba(0,0,0,0.08)]'
                      : 'text-[#5c5b57] hover:text-[#121212]',
                  )}
                >
                  {item.label}
                </a>
              );
            })}
          </div>
        </nav>

        <div className="order-2 flex shrink-0 items-center gap-2.5 md:order-3">
          {isAuthenticated ? (
            <>
              {trimmedWorkspace ? (
                <span
                  title={trimmedWorkspace}
                  className="hidden max-w-[180px] items-center truncate rounded-full border border-[#ebe9e4] bg-white/80 px-3 py-1 text-[12px] font-medium text-[#5c5b57] lg:inline-flex"
                >
                  {trimmedWorkspace}
                </span>
              ) : null}
              <Link
                href="/chat"
                className={cn(
                  'inline-flex min-h-[44px] items-center justify-center whitespace-nowrap rounded-full bg-[#121212] px-4 py-2 text-[13px] font-medium text-[#fbfaf7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-colors hover:bg-[#1b1b1b] md:min-h-[38px]',
                  FOCUS_RING_CLASS,
                )}
              >
                Open WikiMe
              </Link>
            </>
          ) : (
            <Link
              href="/login"
              className={cn(
                'inline-flex min-h-[44px] items-center justify-center whitespace-nowrap rounded-full bg-[#121212] px-4 py-2 text-[13px] font-medium text-[#fbfaf7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-colors hover:bg-[#1b1b1b] md:min-h-[38px]',
                FOCUS_RING_CLASS,
              )}
            >
              Sign in
            </Link>
          )}
        </div>
      </div>
    </header>
  );
}

export default HomeNav;
