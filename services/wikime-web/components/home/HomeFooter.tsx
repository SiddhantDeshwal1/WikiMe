'use client';

import { useEffect, useRef } from 'react';
import Link from 'next/link';
import { cn } from '@/lib/utils';
import { marketingFooterOutfit } from './fonts';
import {
  HOME_FOOTER_CONFIG,
  scrollToHomeSection,
  type HomeFooterNavLink,
  type HomeSectionId,
} from './homeConfig';
import { HomeFooterWordmark } from './HomeFooterWordmark';

export interface HomeFooterProps {
  isAuthenticated: boolean;
  onSelectSection?: (section: HomeSectionId) => void;
  onScrollSettled?: () => void;
}

const COLUMN_HEADING_CLASS =
  'mb-6 text-[11px] font-medium uppercase tracking-[0.18em] text-[#8A8A8E] md:mb-5 md:text-[10.5px]';

const FOOTER_LINK_CLASS =
  'inline-block rounded-sm text-[15.5px] leading-[1.2] text-[#F2F2F2] transition-colors duration-150 ease-out hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-black md:text-[13.5px]';

function isSectionLink(
  link: HomeFooterNavLink,
): link is Extract<HomeFooterNavLink, { sectionId: HomeSectionId }> {
  return 'sectionId' in link;
}

export function HomeFooter({ isAuthenticated, onSelectSection, onScrollSettled }: HomeFooterProps) {
  const cancelScrollRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      cancelScrollRef.current?.();
      cancelScrollRef.current = null;
    };
  }, []);

  return (
    <footer
      className={cn(
        'wm-footer relative w-full overflow-hidden border-t border-white/[0.08] bg-black pb-0',
        marketingFooterOutfit.variable,
      )}
    >
      <div className="mx-auto flex w-full flex-col px-6 pt-14 pb-0 md:w-[84%] md:max-w-[1240px] md:flex-row md:items-start md:justify-between md:px-0 md:pt-[112px] md:pb-[84px]">
        <div className="flex w-full flex-col gap-[20px] md:w-[54%] md:max-w-[620px] md:gap-[18px]">
          <p className="text-[26px] leading-[1.1] font-medium tracking-[-0.02em] text-white md:text-[22px]">
            {HOME_FOOTER_CONFIG.brandName}
          </p>
          <p className="text-[clamp(32px,8.8vw,38px)] leading-[1.18] font-normal tracking-[-0.025em] text-white md:text-[clamp(40px,3.8vw,54px)] md:leading-[1.16]">
            {HOME_FOOTER_CONFIG.tagline}
          </p>
        </div>

        <nav
          aria-label="Footer"
          className="mt-14 grid max-w-[340px] grid-cols-2 gap-x-8 md:mt-0 md:flex md:max-w-none md:items-start md:gap-16 md:pt-10"
        >
          <div>
            <h2 className={COLUMN_HEADING_CLASS}>{HOME_FOOTER_CONFIG.col1Title}</h2>
            <ul className="flex flex-col gap-6 md:gap-4">
              {HOME_FOOTER_CONFIG.col1Links.map((link) => (
                <li key={link.id}>
                  {isSectionLink(link) ? (
                    <a
                      href={link.href}
                      onClick={(event) => {
                        event.preventDefault();
                        cancelScrollRef.current = scrollToHomeSection(
                          link.sectionId,
                          onSelectSection,
                          onScrollSettled,
                        );
                      }}
                      className={FOOTER_LINK_CLASS}
                    >
                      {link.label}
                    </a>
                  ) : (
                    <Link
                      href={link.authHref && isAuthenticated ? link.authHref : link.href}
                      className={FOOTER_LINK_CLASS}
                    >
                      {link.label}
                    </Link>
                  )}
                </li>
              ))}
            </ul>
          </div>

          <div>
            <h2 className={COLUMN_HEADING_CLASS}>{HOME_FOOTER_CONFIG.col2Title}</h2>
            <ul className="flex flex-col gap-6 md:gap-4">
              {HOME_FOOTER_CONFIG.col2Links.map((link) => (
                <li key={link.id}>
                  <Link href={link.href} className={FOOTER_LINK_CLASS}>
                    {link.label}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </nav>
      </div>

      <HomeFooterWordmark />
    </footer>
  );
}

export default HomeFooter;
