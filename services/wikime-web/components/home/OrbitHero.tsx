'use client';

import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import {
  AudioLines,
  BookOpen,
  FileCheck2,
  FileText,
  NotebookPen,
  Pause,
  Play,
  Search,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  HERO_COPY,
  ORBIT_PANELS,
  ORBIT_RING_RADIUS_PX,
  ORBIT_RING_SECONDS,
  type OrbitIconTint,
  type OrbitPanelSpec,
} from './homeConfig';
import { useMotionControl } from './useMotionControl';

export interface OrbitHeroProps {
  isAuthenticated: boolean;
  motionPaused: boolean;
  onToggleMotionPause: () => void;
}

interface ComputedOrbitSlice {
  index: number;
  thetaDeg: number;
  renderWidthPx: number;
  contentLeftPx: number;
}

interface ComputedOrbitPanel {
  spec: OrbitPanelSpec;
  totalWidthPx: number;
  initialBack: boolean;
  slices: readonly ComputedOrbitSlice[];
}

const FOCUS_RING_CLASS =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#121212] focus-visible:ring-offset-2 focus-visible:ring-offset-[#fbfaf7]';

const ICON_TINT_CLASSES: Record<OrbitIconTint, string> = {
  lime: 'bg-[#e9f5c8] text-[#3e5714]',
  lavender: 'bg-[#ebe6fa] text-[#4c3a8a]',
  peach: 'bg-[#fbe6d8] text-[#8a451c]',
  cobalt: 'bg-[#e1ecfe] text-[#244e94]',
  rose: 'bg-[#fae2e8] text-[#8a2c48]',
  mint: 'bg-[#dcf5ec] text-[#1c664f]',
};

const EQ_BAR_HEIGHTS = [10, 18, 13, 22, 15, 11] as const;

function normalizeDeg(deg: number): number {
  const mod = ((deg % 360) + 540) % 360;
  return mod - 180;
}

function renderPanelIcon(panelId: string) {
  switch (panelId) {
    case 'documents':
      return <FileText className="h-3.5 w-3.5" aria-hidden="true" />;
    case 'notes':
      return <NotebookPen className="h-3.5 w-3.5" aria-hidden="true" />;
    case 'transcripts':
      return <AudioLines className="h-3.5 w-3.5" aria-hidden="true" />;
    case 'summaries':
      return <FileCheck2 className="h-3.5 w-3.5" aria-hidden="true" />;
    case 'sources':
      return <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />;
    case 'recall':
      return <Search className="h-3.5 w-3.5" aria-hidden="true" />;
    default:
      return <FileText className="h-3.5 w-3.5" aria-hidden="true" />;
  }
}

function getPanelFaceStyle(kind: OrbitPanelSpec['kind']): React.CSSProperties {
  switch (kind) {
    case 'dark':
      return {
        background: 'linear-gradient(155deg, rgba(24,24,26,0.92), rgba(14,14,16,0.88))',
        boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.16), inset 0 -1px 0 rgba(0,0,0,0.4)',
      };
    case 'glass':
      return {
        background: 'linear-gradient(145deg, rgba(255,255,255,0.58), rgba(245,243,238,0.34))',
        boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.85), inset 0 0 0 1px rgba(18,18,18,0.08)',
      };
    case 'tile':
      return {
        background: '#f2efe8',
        boxShadow: 'inset 0 0 0 1px rgba(18,18,18,0.12)',
      };
    case 'card':
    default:
      return {
        background: 'linear-gradient(150deg, rgba(253,253,252,0.92), rgba(247,245,240,0.82))',
        boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.9), inset 0 0 0 1px rgba(18,18,18,0.09)',
      };
  }
}

function PanelSurfaceContent({
  spec,
  totalWidthPx,
}: {
  spec: OrbitPanelSpec;
  totalWidthPx: number;
}) {
  if (spec.kind === 'tile' && spec.imageSrc) {
    return (
      <div
        className="wm-home-orbit-panel-content relative h-full w-full"
        style={{ width: `${totalWidthPx.toFixed(2)}px`, height: `${spec.heightPx}px` }}
      >
        <Image
          src={spec.imageSrc}
          alt=""
          width={Math.round(totalWidthPx)}
          height={Math.round(spec.heightPx)}
          unoptimized
          draggable={false}
          className="h-full w-full select-none object-cover"
          style={{ objectPosition: spec.imagePosition ?? '50% 50%' }}
        />
        <div className="pointer-events-none absolute inset-0 bg-gradient-to-b from-white/15 via-transparent to-black/10" />
      </div>
    );
  }

  if (spec.kind === 'card') {
    const tintClass = spec.iconTint ? ICON_TINT_CLASSES[spec.iconTint] : ICON_TINT_CLASSES.lime;
    return (
      <div
        className="wm-home-orbit-panel-content relative flex h-full flex-col justify-between px-3.5 py-2.5"
        style={{ width: `${totalWidthPx.toFixed(2)}px`, height: `${spec.heightPx}px` }}
      >
        {spec.cardBackdropSrc ? (
          <Image
            src={spec.cardBackdropSrc}
            alt=""
            width={Math.round(totalWidthPx)}
            height={Math.round(spec.heightPx)}
            unoptimized
            draggable={false}
            className="pointer-events-none absolute inset-0 h-full w-full select-none object-cover opacity-[0.14]"
          />
        ) : null}
        <div className="relative z-10 flex items-center gap-2">
          <span
            className={cn(
              'inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full shadow-[inset_0_0_0_1px_rgba(18,18,18,0.06)]',
              tintClass,
            )}
          >
            {renderPanelIcon(spec.id)}
          </span>
          {spec.label ? (
            <span className="truncate text-[12px] font-semibold tracking-[-0.015em] text-[#121212]">
              {spec.label}
            </span>
          ) : null}
        </div>
        {spec.supportingText ? (
          <p className="relative z-10 line-clamp-2 text-[10.5px] leading-[1.3] text-[#5c5b57]">
            {spec.supportingText}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div
      className="wm-home-orbit-panel-content h-full w-full"
      style={{ width: `${totalWidthPx.toFixed(2)}px`, height: `${spec.heightPx}px` }}
    />
  );
}

function EqBars() {
  return (
    <div className="flex h-6 items-end gap-1" aria-hidden="true">
      {EQ_BAR_HEIGHTS.map((heightPx, idx) => (
        <span
          key={idx}
          className="wm-home-eq-bar block w-1 origin-bottom rounded-full bg-[#121212]/75"
          style={{
            height: `${heightPx}px`,
            animationDelay: `${idx * 130}ms`,
          }}
        />
      ))}
    </div>
  );
}

function FormatSymbols() {
  return (
    <div className="flex items-center -space-x-1.5" aria-hidden="true">
      {HERO_COPY.documentFormatSymbols.map((fmt, idx) => (
        <span
          key={fmt}
          className="wm-home-symbol-pop inline-flex h-7 min-w-[34px] items-center justify-center rounded-full border border-[#fbfaf7] bg-[#121212]/[0.06] px-2 text-[10px] font-semibold tracking-[0.03em] text-[#121212] shadow-xs"
          style={{ animationDelay: `${1300 + idx * 90}ms` }}
        >
          {fmt}
        </span>
      ))}
      <span
        className="wm-home-symbol-pop inline-flex h-7 w-7 items-center justify-center rounded-full border border-[#fbfaf7] bg-[#121212] text-[11px] font-semibold text-[#fbfaf7]"
        style={{ animationDelay: '1660ms' }}
      >
        +
      </span>
    </div>
  );
}

export function OrbitHero({ isAuthenticated, motionPaused, onToggleMotionPause }: OrbitHeroProps) {
  const sectionRef = useRef<HTMLElement | null>(null);
  const stageWrapRef = useRef<HTMLDivElement | null>(null);
  const spinRef = useRef<HTMLDivElement | null>(null);
  const panelRefs = useRef<Array<HTMLDivElement | null>>([]);
  const angleRef = useRef<number>(0);
  const lastFrameRef = useRef<number | null>(null);
  const badgePathId = useId();
  const [stageScale, setStageScale] = useState<number>(1);

  const { isReducedMotion, isPaused: motionPausedEffective } = useMotionControl(
    sectionRef,
    motionPaused,
  );

  const computedPanels = useMemo<readonly ComputedOrbitPanel[]>(() => {
    return ORBIT_PANELS.map((spec) => {
      const sliceCount = Math.max(1, Math.round(spec.arcDeg / 3.4));
      const sliceDeg = spec.arcDeg / sliceCount;
      const sliceRad = (sliceDeg * Math.PI) / 180;
      const chord = 2 * ORBIT_RING_RADIUS_PX * Math.sin(sliceRad / 2);
      const renderWidthPx = chord + 1.6;
      const totalWidthPx = ORBIT_RING_RADIUS_PX * ((spec.arcDeg * Math.PI) / 180);
      const sliceFlatStep = totalWidthPx / sliceCount;

      const slices: ComputedOrbitSlice[] = Array.from({ length: sliceCount }, (_, index) => {
        const offsetDeg = -spec.arcDeg / 2 + (index + 0.5) * sliceDeg;
        return {
          index,
          thetaDeg: spec.phiDeg + offsetDeg,
          renderWidthPx,
          contentLeftPx: -(index * sliceFlatStep) - (renderWidthPx - sliceFlatStep) / 2,
        };
      });

      return {
        spec,
        totalWidthPx,
        initialBack: Math.abs(normalizeDeg(spec.phiDeg)) > 90,
        slices,
      };
    });
  }, []);

  const mobileHighlightPanels = useMemo(
    () => ORBIT_PANELS.filter((panel) => panel.kind === 'card' && panel.label),
    [],
  );

  useEffect(() => {
    const el = stageWrapRef.current;
    if (!el || typeof ResizeObserver === 'undefined') {
      return;
    }

    const updateScale = (width: number) => {
      if (width <= 0) return;
      const next = Math.min(1, Math.max(0.45, width / 1440));
      setStageScale((prev) => (Math.abs(prev - next) < 0.002 ? prev : next));
    };

    updateScale(el.getBoundingClientRect().width);
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) {
        updateScale(entry.contentRect.width);
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const syncPanelsAtAngle = (deg: number) => {
      if (spinRef.current) {
        spinRef.current.style.transform = `rotateY(${deg.toFixed(3)}deg)`;
      }
      for (let i = 0; i < computedPanels.length; i += 1) {
        const panelEl = panelRefs.current[i];
        const panel = computedPanels[i];
        if (!panelEl || !panel) continue;
        const worldDeg = normalizeDeg(panel.spec.phiDeg + deg);
        const nextBack = Math.abs(worldDeg) > 90 ? 'true' : 'false';
        if (panelEl.getAttribute('data-back') !== nextBack) {
          panelEl.setAttribute('data-back', nextBack);
        }
      }
    };

    if (isReducedMotion) {
      angleRef.current = 0;
      lastFrameRef.current = null;
      syncPanelsAtAngle(0);
      return;
    }

    if (motionPausedEffective) {
      lastFrameRef.current = null;
      syncPanelsAtAngle(angleRef.current);
      return;
    }

    let rafId = 0;
    const degPerSec = 360 / ORBIT_RING_SECONDS;

    const tick = (now: number) => {
      if (lastFrameRef.current === null) {
        lastFrameRef.current = now;
      }
      const dtSec = Math.min(0.1, Math.max(0, (now - lastFrameRef.current) / 1000));
      lastFrameRef.current = now;
      angleRef.current = (angleRef.current + degPerSec * dtSec) % 360;
      syncPanelsAtAngle(angleRef.current);
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [computedPanels, isReducedMotion, motionPausedEffective]);

  return (
    <section
      id="features"
      ref={sectionRef}
      data-motion-paused={motionPausedEffective ? 'true' : undefined}
      data-still={isReducedMotion ? 'true' : undefined}
      className="relative overflow-x-clip pb-12 pt-8 sm:pt-10 md:pb-16 md:pt-12"
    >
      {/* Shared Headline + Subtitle + Primary/Secondary Actions (single semantic tree) */}
      <div className="mx-auto max-w-[1272px] px-4 text-center sm:px-6 lg:px-8">
        <h1 className="wm-home-serif text-[46px] leading-[0.98] font-medium tracking-[-0.04em] text-[#121212] sm:text-[54px] md:text-[78px] md:leading-[0.9] lg:text-[96px]">
          <span className="wm-home-in-l1 block">{HERO_COPY.titleLine1}</span>
          <span className="wm-home-in-l2 block font-normal italic">{HERO_COPY.titleLine2}</span>
        </h1>

        <p className="wm-home-in-sub mx-auto mt-5 max-w-[540px] text-[16px] leading-[1.45] text-[#5c5b57] md:text-[18px]">
          {HERO_COPY.subtitleLines[0]} <br className="hidden sm:inline" />
          {HERO_COPY.subtitleLines[1]}
        </p>

        <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
          <Link
            href={isAuthenticated ? '/chat' : '/signup'}
            className={cn(
              'wm-home-in-cta1 inline-flex min-h-[44px] items-center justify-center rounded-full bg-[#121212] px-6 py-2.5 text-[14px] font-medium text-[#fbfaf7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-colors hover:bg-[#1b1b1b]',
              FOCUS_RING_CLASS,
            )}
          >
            {HERO_COPY.primaryCta}
          </Link>
          <a
            href="#how-it-works"
            className={cn(
              'wm-home-in-cta2 inline-flex min-h-[44px] items-center justify-center rounded-full border border-[#121212]/15 bg-white/80 px-6 py-2.5 text-[14px] font-medium text-[#121212] shadow-[0_1px_2px_rgba(0,0,0,0.03)] transition-colors hover:bg-white',
              FOCUS_RING_CLASS,
            )}
          >
            {HERO_COPY.secondaryCta}
          </a>
        </div>
      </div>

      {/* Mobile Presentation (< md): normal document flow artwork + badges + stacked supporting cards */}
      <div className="mt-8 block space-y-6 px-4 md:hidden">
        <div className="relative mx-auto w-full max-w-[360px] rounded-[28px] border border-[#121212]/10 bg-[#fdfdfc] p-4 shadow-[0_14px_40px_-20px_rgba(18,18,18,0.16)]">
          <div className="relative mx-auto flex justify-center">
            <Image
              src={HERO_COPY.figureImageSrc}
              alt=""
              aria-hidden="true"
              width={1440}
              height={1074}
              unoptimized
              priority
              draggable={false}
              className="h-auto w-full max-w-[270px] select-none object-contain"
            />
          </div>
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            {mobileHighlightPanels.map((panel) => {
              const tintClass = panel.iconTint
                ? ICON_TINT_CLASSES[panel.iconTint]
                : ICON_TINT_CLASSES.lime;
              return (
                <span
                  key={panel.id}
                  className="inline-flex items-center gap-1.5 rounded-full border border-[#121212]/10 bg-white/90 px-2.5 py-1 text-[12px] font-medium text-[#121212] shadow-[0_1px_2px_rgba(0,0,0,0.04)] backdrop-blur-sm"
                >
                  <span
                    className={cn(
                      'inline-flex h-5 w-5 items-center justify-center rounded-full',
                      tintClass,
                    )}
                  >
                    {renderPanelIcon(panel.id)}
                  </span>
                  <span>{panel.label}</span>
                </span>
              );
            })}
          </div>
        </div>

        <div className="mx-auto grid max-w-[440px] grid-cols-1 gap-4">
          <div className="rounded-[20px] border border-[#121212]/10 bg-[#fdfdfc] p-5 shadow-[0_10px_28px_-18px_rgba(18,18,18,0.15)]">
            <div className="mb-3 flex items-center justify-between">
              <EqBars />
            </div>
            <p className="text-[16px] leading-[1.2] font-medium text-[#121212]">
              {HERO_COPY.leftCard.titleLine1}
              <br />
              {HERO_COPY.leftCard.titleLine2}
            </p>
            <p className="mt-2 text-[13px] leading-[1.45] text-[#5c5b57]">
              {HERO_COPY.leftCard.bodyLine1} {HERO_COPY.leftCard.bodyLine2}
            </p>
          </div>

          <div className="rounded-[20px] border border-[#121212]/10 bg-[#fdfdfc] p-5 shadow-[0_10px_28px_-18px_rgba(18,18,18,0.15)]">
            <div className="mb-3">
              <FormatSymbols />
            </div>
            <p className="text-[16px] leading-[1.2] font-medium text-[#121212]">
              {HERO_COPY.rightCard.titleLine1}
              <br />
              {HERO_COPY.rightCard.titleLine2}
            </p>
            <p className="mt-2 text-[13px] leading-[1.45] text-[#5c5b57]">
              {HERO_COPY.rightCard.bodyLine1} {HERO_COPY.rightCard.bodyLine2}
            </p>
          </div>
        </div>
      </div>

      {/* Desktop / Tablet Artwork Stage (md+): independently scaled 1440x560 composition */}
      <div
        ref={stageWrapRef}
        className="relative mt-4 hidden w-full overflow-hidden md:block"
        style={
          {
            '--oh-s': String(stageScale),
            height: 'calc(560px * var(--oh-s, 1))',
          } as React.CSSProperties
        }
      >
        <div
          className="wm-oh-stage absolute top-0 left-1/2 -ml-[720px] h-[560px] w-[1440px] origin-top"
          style={{ transform: 'scale(var(--oh-s, 1))' }}
        >
          {/* Connector SVGs */}
          <svg
            aria-hidden="true"
            viewBox="0 0 265 120"
            fill="none"
            className="pointer-events-none absolute top-[156px] left-[255px] h-[120px] w-[265px]"
          >
            <path
              d="M 12 22 C 92 22, 138 78, 250 88"
              stroke="#d6d3cc"
              strokeWidth="1.2"
              strokeLinecap="round"
              className="wm-home-line-draw"
              style={{ '--len': 280 } as React.CSSProperties}
            />
            <path d="M 12 22 C 92 22, 138 78, 250 88" fill="none" className="wm-home-line-pulse" />
          </svg>

          <svg
            aria-hidden="true"
            viewBox="0 0 265 120"
            fill="none"
            className="pointer-events-none absolute top-[148px] right-[255px] h-[120px] w-[265px]"
          >
            <path
              d="M 253 20 C 172 20, 128 76, 16 86"
              stroke="#d6d3cc"
              strokeWidth="1.2"
              strokeLinecap="round"
              className="wm-home-line-draw"
              style={{ '--len': 280 } as React.CSSProperties}
            />
            <path
              d="M 253 20 C 172 20, 128 76, 16 86"
              fill="none"
              className="wm-home-line-pulse wm-home-line-pulse-delay"
            />
          </svg>

          {/* 3D Perspective Stage for Sculptural Head + 339px Curved Glass Orbit */}
          <div
            className="pointer-events-none absolute inset-0"
            style={{
              perspective: '1100px',
              transformStyle: 'preserve-3d',
            }}
          >
            <div
              className="absolute top-[8px] left-1/2 -ml-[365px] h-[544px] w-[730px]"
              style={{ transform: 'translateZ(0px)' }}
            >
              <Image
                src={HERO_COPY.figureImageSrc}
                alt={HERO_COPY.figureImageAlt}
                width={1440}
                height={1074}
                unoptimized
                priority
                draggable={false}
                className="wm-home-in-head h-full w-full select-none object-contain"
              />
            </div>

            <div
              aria-hidden="true"
              className="wm-home-in-ring pointer-events-none absolute top-[174px] left-1/2"
              style={{ transformStyle: 'preserve-3d' }}
            >
              <div
                style={{
                  transformStyle: 'preserve-3d',
                  transform: 'rotateX(12deg) rotateZ(-2.4deg)',
                }}
              >
                <div
                  ref={spinRef}
                  className="spin"
                  style={{
                    transformStyle: 'preserve-3d',
                    transform: 'rotateY(0deg)',
                  }}
                >
                  {computedPanels.map((panel, panelIndex) => (
                    <div
                      key={panel.spec.id}
                      ref={(el) => {
                        panelRefs.current[panelIndex] = el;
                      }}
                      data-back={panel.initialBack ? 'true' : 'false'}
                      className="wm-home-orbit-panel pointer-events-none absolute inset-0"
                      style={{ transformStyle: 'preserve-3d' }}
                    >
                      {panel.slices.map((slice) => (
                        <div
                          key={slice.index}
                          className="absolute left-1/2 overflow-hidden"
                          style={{
                            top: `${panel.spec.yOffsetPx}px`,
                            width: `${slice.renderWidthPx.toFixed(2)}px`,
                            height: `${panel.spec.heightPx}px`,
                            marginLeft: `${(-slice.renderWidthPx / 2).toFixed(2)}px`,
                            transform: `rotateY(${slice.thetaDeg.toFixed(3)}deg) translateZ(${ORBIT_RING_RADIUS_PX}px)`,
                            backfaceVisibility: 'visible',
                          }}
                        >
                          <div
                            className="wm-home-orbit-panel-face absolute inset-0"
                            style={getPanelFaceStyle(panel.spec.kind)}
                          />
                          <div
                            className="absolute top-0 bottom-0"
                            style={{
                              left: `${slice.contentLeftPx.toFixed(2)}px`,
                              width: `${panel.totalWidthPx.toFixed(2)}px`,
                            }}
                          >
                            <PanelSurfaceContent
                              spec={panel.spec}
                              totalWidthPx={panel.totalWidthPx}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {/* Left Floating Card (cardL) */}
          <div className="wm-home-in-card-l absolute top-[96px] left-[82px] w-[238px]">
            <div className="wm-home-float-a rounded-[20px] border border-[#121212]/10 bg-[#fdfdfc]/92 p-4 shadow-[0_14px_34px_-16px_rgba(18,18,18,0.18),inset_0_1px_0_rgba(255,255,255,0.9)] backdrop-blur-md">
              <div className="mb-3 flex items-center justify-between">
                <EqBars />
              </div>
              <p className="text-[15px] leading-[1.2] font-medium text-[#121212]">
                {HERO_COPY.leftCard.titleLine1}
                <br />
                {HERO_COPY.leftCard.titleLine2}
              </p>
              <p className="mt-1.5 text-[12px] leading-[1.4] text-[#5c5b57]">
                {HERO_COPY.leftCard.bodyLine1}
                <br />
                {HERO_COPY.leftCard.bodyLine2}
              </p>
            </div>
          </div>

          {/* Right Floating Card (cardR) */}
          <div className="wm-home-in-card-r absolute top-[84px] right-[82px] w-[248px]">
            <div className="wm-home-float-b rounded-[20px] border border-[#121212]/10 bg-[#fdfdfc]/92 p-4 shadow-[0_14px_34px_-16px_rgba(18,18,18,0.18),inset_0_1px_0_rgba(255,255,255,0.9)] backdrop-blur-md">
              <div className="mb-3">
                <FormatSymbols />
              </div>
              <p className="text-[15px] leading-[1.2] font-medium text-[#121212]">
                {HERO_COPY.rightCard.titleLine1}
                <br />
                {HERO_COPY.rightCard.titleLine2}
              </p>
              <p className="mt-1.5 text-[12px] leading-[1.4] text-[#5c5b57]">
                {HERO_COPY.rightCard.bodyLine1}
                <br />
                {HERO_COPY.rightCard.bodyLine2}
              </p>
            </div>
          </div>

          {/* Circular Rotating Badge */}
          <div
            aria-hidden="true"
            className="wm-home-in-badge pointer-events-none absolute top-[374px] right-[230px] flex h-[112px] w-[112px] items-center justify-center"
          >
            <svg viewBox="0 0 112 112" className="wm-home-spin-badge h-full w-full">
              <defs>
                <path id={badgePathId} d="M 56,56 m -38,0 a 38,38 0 1,1 76,0 a 38,38 0 1,1 -76,0" />
              </defs>
              <text fill="#5c5b57" fontSize="8.2" fontWeight="500" letterSpacing="2.4">
                <textPath href={`#${badgePathId}`} startOffset="2%" textLength="228">
                  {HERO_COPY.badgeText}
                </textPath>
              </text>
            </svg>
            <svg
              viewBox="0 0 24 24"
              className="wm-home-twinkle absolute h-4 w-4 text-[#121212]"
              fill="currentColor"
            >
              <path d="M12 2L14.2 9.8L22 12L14.2 14.2L12 22L9.8 14.2L2 12L9.8 9.8L12 2Z" />
            </svg>
          </div>
        </div>
      </div>

      {/* Lower Corners + Motion Pause/Resume Toggle (single crisp unscaled bar across breakpoints) */}
      <div className="mx-auto mt-6 flex max-w-[1272px] flex-col items-center justify-between gap-4 px-4 sm:px-6 md:mt-4 md:flex-row lg:px-8">
        <p className="wm-home-in-corner text-center text-[13px] leading-[1.45] text-[#5c5b57] md:text-left">
          {HERO_COPY.lowerLeftCaptionLines[0]}
          <br />
          {HERO_COPY.lowerLeftCaptionLines[1]}
        </p>

        <div className="wm-home-in-corner flex flex-col items-center gap-3 text-center md:flex-row md:gap-5 md:text-right">
          <p className="text-[13px] leading-[1.45] text-[#5c5b57]">
            {HERO_COPY.lowerRightCaptionLines[0]}
            <br />
            {HERO_COPY.lowerRightCaptionLines[1]}
          </p>

          <button
            type="button"
            onClick={onToggleMotionPause}
            aria-pressed={motionPaused}
            className={cn(
              'inline-flex min-h-[44px] items-center gap-2 rounded-full border border-[#121212]/12 bg-white/80 px-4 py-2 text-[12px] font-medium text-[#5c5b57] shadow-[0_1px_2px_rgba(0,0,0,0.03)] transition-colors hover:bg-white hover:text-[#121212]',
              FOCUS_RING_CLASS,
            )}
          >
            {motionPaused ? (
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <Pause className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{motionPaused ? 'Resume motion' : 'Pause motion'}</span>
          </button>
        </div>
      </div>
    </section>
  );
}

export default OrbitHero;
