'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { marketingInter, marketingNewsreader } from './fonts';
import { type HomeSectionId } from './homeConfig';
import { HomeFooter } from './HomeFooter';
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

export function LandingPage() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);

  const [activeSection, setActiveSection] = useState<HomeSectionId>('features');
  const isProgrammaticScrollRef = useRef(false);

  const handleSelectSection = useCallback((section: HomeSectionId) => {
    isProgrammaticScrollRef.current = true;
    setActiveSection(section);
  }, []);

  const handleScrollSettled = useCallback(() => {
    isProgrammaticScrollRef.current = false;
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

      <HomeFooter
        isAuthenticated={isAuthenticated}
        onSelectSection={handleSelectSection}
        onScrollSettled={handleScrollSettled}
      />
    </div>
  );
}

export default LandingPage;
