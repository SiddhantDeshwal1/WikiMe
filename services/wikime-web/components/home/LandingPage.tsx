'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { marketingInter, marketingNewsreader } from './fonts';
import { HOME_NAV_ITEMS, scrollToHomeSection, type HomeSectionId } from './homeConfig';
import { HomeNav } from './HomeNav';
import { OrbitHero } from './OrbitHero';
import { OrbitalGalleryHero } from './OrbitalGalleryHero';
import { PricingSection } from './PricingSection';

const OBSERVED_SECTION_IDS: readonly HomeSectionId[] = [
  'features',
  'sources',
  'how-it-works',
  'pricing',
];

const FOOTER_LINK_CLASS =
  'text-[#5c5b57] transition-colors hover:text-[#121212] rounded-full px-1.5 py-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]';

export function LandingPage() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);

  const [activeSection, setActiveSection] = useState<HomeSectionId>('features');
  const isProgrammaticScrollRef = useRef(false);
  const cancelScrollRef = useRef<(() => void) | null>(null);

  const handleSelectSection = useCallback((section: HomeSectionId) => {
    isProgrammaticScrollRef.current = true;
    setActiveSection(section);
  }, []);

  const handleScrollSettled = useCallback(() => {
    isProgrammaticScrollRef.current = false;
  }, []);

  useEffect(() => {
    return () => {
      cancelScrollRef.current?.();
      cancelScrollRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof IntersectionObserver === 'undefined') {
      return;
    }

    const ratios = new Map<HomeSectionId, number>();

    const pickActiveSection = () => {
      if (isProgrammaticScrollRef.current) {
        return;
      }

      let bestId: HomeSectionId | null = null;
      let bestRatio = 0;

      for (const id of OBSERVED_SECTION_IDS) {
        const ratio = ratios.get(id) ?? 0;
        if (ratio > bestRatio) {
          bestRatio = ratio;
          bestId = id;
        }
      }

      if (bestId) {
        setActiveSection(bestId);
      }
    };

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = entry.target.id as HomeSectionId;
          ratios.set(id, entry.isIntersecting ? entry.intersectionRatio : 0);
        }
        pickActiveSection();
      },
      {
        rootMargin: '-20% 0px -35% 0px',
        threshold: [0, 0.15, 0.35, 0.6],
      },
    );

    const elements = OBSERVED_SECTION_IDS.map((id) => document.getElementById(id)).filter(
      (el): el is HTMLElement => el !== null,
    );

    for (const el of elements) {
      observer.observe(el);
    }

    return () => observer.disconnect();
  }, []);

  return (
    <div
      className={cn(
        'wm-home flex min-h-screen w-full flex-col selection:bg-[#121212] selection:text-[#fbfaf7]',
        marketingNewsreader.variable,
        marketingInter.variable,
      )}
    >
      <HomeNav
        activeSection={activeSection}
        onSelectSection={handleSelectSection}
        onScrollSettled={handleScrollSettled}
        isAuthenticated={isAuthenticated}
      />

      <main className="flex-1">
        <OrbitHero />

        <OrbitalGalleryHero
          isAuthenticated={isAuthenticated}
          onSelectSection={handleSelectSection}
          onScrollSettled={handleScrollSettled}
        />

        <PricingSection />
      </main>

      <footer className="border-t border-[#121212]/10 bg-[#fbfaf7]">
        <div className="mx-auto flex max-w-[1272px] flex-col gap-4 px-5 py-8 sm:flex-row sm:items-center sm:justify-between sm:px-8">
          <Link
            href="/"
            className="inline-flex items-center gap-2 self-start rounded-full px-1 py-1 text-[13px] font-medium text-[#121212] transition-opacity hover:opacity-80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]"
          >
            <WikiMeMark size={16} className="text-[#121212]" />
            <span>WikiMe · Personal knowledge workspace</span>
          </Link>

          <nav
            aria-label="Footer"
            className="flex flex-wrap items-center gap-4 text-[13px] sm:gap-6"
          >
            {HOME_NAV_ITEMS.map((item) => (
              <a
                key={item.id}
                href={item.href}
                onClick={(event) => {
                  event.preventDefault();
                  cancelScrollRef.current = scrollToHomeSection(
                    item.id,
                    handleSelectSection,
                    handleScrollSettled,
                  );
                }}
                className={FOOTER_LINK_CLASS}
              >
                {item.label}
              </a>
            ))}

            {isAuthenticated ? (
              <Link
                href="/chat"
                className="inline-flex items-center rounded-full bg-[#121212] px-3.5 py-1.5 text-[12px] font-medium text-[#fbfaf7] transition-colors hover:bg-[#1b1b1b] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]"
              >
                Open WikiMe
              </Link>
            ) : (
              <>
                <Link href="/login" className={FOOTER_LINK_CLASS}>
                  Sign in
                </Link>
                <Link
                  href="/signup"
                  className="inline-flex items-center rounded-full bg-[#121212] px-3.5 py-1.5 text-[12px] font-medium text-[#fbfaf7] transition-colors hover:bg-[#1b1b1b] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]"
                >
                  Get started
                </Link>
              </>
            )}
          </nav>
        </div>
      </footer>
    </div>
  );
}

export default LandingPage;
