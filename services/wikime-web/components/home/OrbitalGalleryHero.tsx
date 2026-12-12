'use client';

import { useRef } from 'react';
import Link from 'next/link';
import { Pause, Play } from 'lucide-react';
import {
  GALLERY_COPY,
  ORBITAL_GALLERY_PREVIEWS,
  UNIQUE_WORKSPACE_PREVIEWS,
  WORKFLOW_STRIP_STEPS,
} from './homeConfig';
import { useMotionControl } from './useMotionControl';

export interface OrbitalGalleryHeroProps {
  isAuthenticated: boolean;
  motionPaused: boolean;
  onToggleMotionPause: () => void;
}

const ORBIT_STEP_DEG = 360 / ORBITAL_GALLERY_PREVIEWS.length;

function OrbitalBadgeGlyph() {
  return (
    <svg
      viewBox="0 0 24 24"
      className="wm-home-spin-badge h-4 w-4 shrink-0 text-[#5c5b57]"
      fill="none"
      aria-hidden="true"
    >
      <circle
        cx="12"
        cy="12"
        r="9"
        stroke="currentColor"
        strokeWidth="1.25"
        strokeDasharray="3.5 3.5"
      />
      <circle cx="12" cy="3" r="1.75" fill="#121212" />
      <circle cx="12" cy="12" r="2.25" stroke="currentColor" strokeWidth="1.25" />
    </svg>
  );
}

export function OrbitalGalleryHero({
  isAuthenticated,
  motionPaused,
  onToggleMotionPause,
}: OrbitalGalleryHeroProps) {
  const sectionRef = useRef<HTMLElement | null>(null);
  const motionState = useMotionControl(sectionRef, motionPaused);
  const primaryHref = isAuthenticated ? '/chat' : '/signup';

  return (
    <div className="w-full">
      <section
        id="sources"
        ref={sectionRef}
        aria-labelledby="sources-heading"
        data-motion-paused={motionState.isPaused ? 'true' : undefined}
        className="relative flex w-full scroll-mt-36 flex-col items-center justify-center overflow-hidden py-20 md:min-h-[780px] md:scroll-mt-24 md:py-24 lg:min-h-[980px] xl:min-h-[1000px]"
      >
        {/* Tablet & Desktop orbital preview ring */}
        <div
          className="pointer-events-none absolute inset-0 hidden items-center justify-center [--orbit-r:330px] md:flex lg:[--orbit-r:470px] xl:[--orbit-r:500px]"
          aria-hidden="true"
        >
          <div className="absolute h-[calc(var(--orbit-r)*2)] w-[calc(var(--orbit-r)*2)] rounded-full border border-[#121212]/[0.06]" />
          <div className="wm-home-gallery-ring relative h-0 w-0">
            {ORBITAL_GALLERY_PREVIEWS.map((preview, index) => {
              const angleDeg = index * ORBIT_STEP_DEG;
              return (
                <div
                  key={`${preview.id}-${index}`}
                  className="absolute top-0 left-0"
                  style={{
                    transform: `rotate(${angleDeg}deg) translate3d(0, calc(var(--orbit-r) * -1), 0) rotate(${-angleDeg}deg)`,
                  }}
                >
                  <div className="-translate-x-1/2 -translate-y-1/2">
                    <div className="wm-home-gallery-card h-[95px] w-[168px] overflow-hidden rounded-2xl border border-[#e6e3db] bg-white shadow-[0_14px_34px_-18px_rgba(20,20,20,0.22)] lg:h-[120px] lg:w-[213px]">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={preview.imageSrc}
                        alt={preview.alt}
                        width={213}
                        height={120}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Central copy with warm ivory radial feathering for legibility */}
        <div className="relative z-10 mx-auto w-full max-w-[700px] px-5 text-center sm:px-8">
          <div
            className="pointer-events-none absolute -inset-x-10 -inset-y-14 -z-10 hidden md:block"
            style={{
              background:
                'radial-gradient(closest-side, rgba(251, 250, 247, 0.96) 56%, rgba(251, 250, 247, 0.84) 76%, rgba(251, 250, 247, 0) 100%)',
            }}
            aria-hidden="true"
          />

          <div className="inline-flex items-center gap-2.5 rounded-full border border-[#121212]/10 bg-white/85 px-3.5 py-1.5 text-xs font-medium tracking-[0.02em] text-[#5c5b57] shadow-[0_4px_18px_-12px_rgba(18,18,18,0.25)] backdrop-blur-sm">
            <OrbitalBadgeGlyph />
            <span>{GALLERY_COPY.eyebrow}</span>
          </div>

          <h2
            id="sources-heading"
            className="wm-home-serif mt-6 text-[2.5rem] leading-[1.06] font-normal tracking-[-0.025em] text-balance text-[#121212] sm:text-[3.25rem] lg:text-[4rem]"
          >
            <span className="block">{GALLERY_COPY.titleLine1}</span>
            <span className="block italic">{GALLERY_COPY.titleLine2}</span>
          </h2>

          <p className="mx-auto mt-5 max-w-[540px] text-base leading-relaxed text-pretty text-[#5c5b57] sm:text-[1.0625rem]">
            {GALLERY_COPY.subtitle}
          </p>

          <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
            <Link
              href={primaryHref}
              className="inline-flex h-12 items-center justify-center rounded-full bg-[#121212] px-6 text-[0.9375rem] font-medium text-[#fbfaf7] transition-colors hover:bg-[#2a2a2a] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#121212]"
            >
              {GALLERY_COPY.primaryCta}
            </Link>
            <a
              href="#how-it-works"
              className="inline-flex h-12 items-center justify-center rounded-full border border-[#121212]/15 bg-white/85 px-6 text-[0.9375rem] font-medium text-[#121212] backdrop-blur-sm transition-colors hover:border-[#121212]/30 hover:bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#121212]"
            >
              {GALLERY_COPY.secondaryCta}
            </a>
          </div>

          <div className="mt-6 flex flex-wrap items-center justify-center gap-3 text-xs text-[#5c5b57]">
            <span>{GALLERY_COPY.previewDisclosure}</span>
            <span aria-hidden="true" className="hidden text-[#121212]/25 md:inline">
              ·
            </span>
            <button
              type="button"
              aria-pressed={motionPaused}
              onClick={onToggleMotionPause}
              className="inline-flex items-center gap-1.5 rounded-full border border-[#121212]/12 bg-[#fbfaf7]/90 px-3 py-1 text-xs font-medium text-[#5c5b57] transition-colors hover:border-[#121212]/25 hover:text-[#121212] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#121212]"
            >
              {motionPaused ? (
                <Play className="h-3 w-3" aria-hidden="true" />
              ) : (
                <Pause className="h-3 w-3" aria-hidden="true" />
              )}
              <span>{motionPaused ? 'Resume motion' : 'Pause motion'}</span>
            </button>
          </div>
        </div>

        {/* Mobile (< md) horizontal snap gallery of the 5 unique previews */}
        <div className="mt-10 w-full md:hidden">
          <div
            role="region"
            aria-label="Workspace previews"
            className="flex w-full max-w-full snap-x snap-mandatory gap-4 overflow-x-auto px-5 pb-4"
          >
            {UNIQUE_WORKSPACE_PREVIEWS.map((preview) => (
              <figure
                key={preview.id}
                className="w-[82vw] max-w-[320px] shrink-0 snap-center overflow-hidden rounded-2xl border border-[#e6e3db] bg-white shadow-[0_14px_34px_-18px_rgba(20,20,20,0.18)]"
              >
                <div className="aspect-video w-full overflow-hidden bg-[#f3f1eb]">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={preview.imageSrc}
                    alt={preview.alt}
                    width={213}
                    height={120}
                    loading="lazy"
                    className="h-full w-full object-cover"
                  />
                </div>
                <figcaption className="p-4 text-left">
                  <p className="text-sm font-medium text-[#121212]">{preview.title}</p>
                  <p className="mt-1 text-xs leading-relaxed text-[#5c5b57]">{preview.caption}</p>
                </figcaption>
              </figure>
            ))}
          </div>
        </div>
      </section>

      {/* Seamless 3-column workflow strip */}
      <div
        id="how-it-works"
        role="region"
        aria-label="How WikiMe works"
        className="mx-auto w-full max-w-[1272px] scroll-mt-36 border-t border-[#121212]/10 px-5 py-14 sm:px-8 md:scroll-mt-24 lg:py-16"
      >
        <ol className="grid grid-cols-1 gap-6 md:grid-cols-3">
          {WORKFLOW_STRIP_STEPS.map((step) => (
            <li
              key={step.id}
              className="rounded-2xl border border-[#121212]/10 bg-[#fdfdfc] p-6 sm:p-7"
            >
              <span className="font-mono text-xs font-medium tracking-[0.14em] text-[#5c5b57]">
                {step.step}
              </span>
              <h3 className="wm-home-serif mt-3 text-2xl font-normal tracking-[-0.015em] text-[#121212]">
                {step.title}
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-[#5c5b57]">{step.description}</p>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}
