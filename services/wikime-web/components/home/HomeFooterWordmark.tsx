'use client';

import { useId } from 'react';
import { HOME_FOOTER_CONFIG } from './homeConfig';

export interface HomeFooterWordmarkProps {
  accentLight?: string;
  accentMid?: string;
  accentDark?: string;
}

const EXTRUSION_STEPS = 24;
const EXTRUSION_DX = -1.05;
const EXTRUSION_DY = -0.85;

/**
 * Geometric precision paths for lowercase "wikime" in a 1200x290 viewBox.
 * Authored with optical overshoots and uniform stem proportions so 3D extrusion
 * walls remain crisp across all browsers, viewports, and zoom levels.
 */
const WIKIME_GLYPH_PATHS = [
  // w
  'M 49 95 H 91 L 125 212 L 155 95 H 191 L 221 212 L 255 95 H 297 L 243 262 H 201 L 173 156 L 145 262 H 103 Z',
  // i (left) stem
  'M 324 95 H 366 V 262 H 324 Z',
  // k (unified single-contour ascender + diagonal arms)
  'M 405 38 H 447 V 164 L 519 95 H 571 L 495 174 L 575 262 H 521 L 447 186 V 262 H 405 Z',
  // i (right) stem
  'M 604 95 H 646 V 262 H 604 Z',
  // m (geometric rounded-shoulder arches)
  'M 685 262 V 95 H 723 V 115 C 733 98 749 91 768 91 C 792 91 808 103 815 121 C 826 100 844 91 867 91 C 908 91 933 116 933 160 V 262 H 893 V 162 C 893 138 880 127 861 127 C 841 127 829 141 829 164 V 262 H 789 V 162 C 789 138 776 127 757 127 C 737 127 725 141 725 164 V 262 Z',
  // e (outer bowl + open mouth + inner D-eye counter via evenodd)
  'M 1151 188 C 1151 128 1113 91 1059 91 C 1005 91 967 129 967 179 C 967 230 1006 267 1061 267 C 1101 267 1130 251 1145 227 L 1113 209 C 1101 224 1084 233 1062 233 C 1031 233 1009 216 1006 192 H 1151 Z M 1007 164 C 1010 140 1030 124 1059 124 C 1087 124 1107 139 1111 164 Z',
] as const;

const WIKIME_DOTS = [
  { cx: 345, cy: 56, r: 22 },
  { cx: 625, cy: 56, r: 22 },
] as const;

function parseHexChannel(hex: string, start: number): number {
  const value = Number.parseInt(hex.slice(start, start + 2), 16);
  return Number.isFinite(value) ? value : 0;
}

function interpolateHex(fromHex: string, toHex: string, ratio: number): string {
  const clamped = Math.min(1, Math.max(0, ratio));
  const cleanFrom = fromHex.replace('#', '').padEnd(6, '0');
  const cleanTo = toHex.replace('#', '').padEnd(6, '0');

  const r1 = parseHexChannel(cleanFrom, 0);
  const g1 = parseHexChannel(cleanFrom, 2);
  const b1 = parseHexChannel(cleanFrom, 4);

  const r2 = parseHexChannel(cleanTo, 0);
  const g2 = parseHexChannel(cleanTo, 2);
  const b2 = parseHexChannel(cleanTo, 4);

  const r = Math.round(r1 + (r2 - r1) * clamped)
    .toString(16)
    .padStart(2, '0');
  const g = Math.round(g1 + (g2 - g1) * clamped)
    .toString(16)
    .padStart(2, '0');
  const b = Math.round(b1 + (b2 - b1) * clamped)
    .toString(16)
    .padStart(2, '0');

  return `#${r}${g}${b}`;
}

function getExtrusionColor(stepFromFront: number, accentMid: string, accentDark: string): string {
  // 0 = farthest back wall (#000000), 1 = nearest wall behind front face (accentMid)
  const t = 1 - (stepFromFront - 1) / (EXTRUSION_STEPS - 1);
  if (t <= 0.35) {
    return interpolateHex('#000000', accentDark, t / 0.35);
  }
  return interpolateHex(accentDark, accentMid, (t - 0.35) / 0.65);
}

export function HomeFooterWordmark({
  accentLight = HOME_FOOTER_CONFIG.accentLight,
  accentMid = HOME_FOOTER_CONFIG.accentMid,
  accentDark = HOME_FOOTER_CONFIG.accentDark,
}: HomeFooterWordmarkProps) {
  const uid = useId().replace(/:/g, '');
  const glyphsId = `wm-footer-glyphs-${uid}`;
  const faceLinearId = `wm-footer-face-linear-${uid}`;
  const faceRadialId = `wm-footer-face-radial-${uid}`;
  const specularFilterId = `wm-footer-specular-${uid}`;

  const extrusionLayers = Array.from({ length: EXTRUSION_STEPS }, (_, idx) => {
    const step = EXTRUSION_STEPS - idx;
    return {
      step,
      dx: Number((step * EXTRUSION_DX).toFixed(2)),
      dy: Number((step * EXTRUSION_DY).toFixed(2)),
      fill: getExtrusionColor(step, accentMid, accentDark),
    };
  });

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none relative mt-14 w-full select-none md:mt-0"
    >
      <div className="mx-auto w-[225vw] max-w-none -translate-x-[6%] translate-y-[34%] md:w-[94vw] md:max-w-[1440px] md:translate-x-0">
        <svg
          data-testid="home-footer-wordmark"
          viewBox="0 0 1200 290"
          fill="none"
          xmlns="http://www.w3.org/2000/svg"
          className="block h-auto w-full overflow-visible"
        >
          <defs>
            <g id={glyphsId}>
              {WIKIME_GLYPH_PATHS.map((d, index) => (
                <path key={index} d={d} fillRule="evenodd" />
              ))}
              {WIKIME_DOTS.map((dot, index) => (
                <circle key={index} cx={dot.cx} cy={dot.cy} r={dot.r} />
              ))}
            </g>

            <linearGradient id={faceLinearId} x1="88%" y1="4%" x2="18%" y2="96%">
              <stop offset="0%" stopColor={accentLight} />
              <stop offset="44%" stopColor={accentMid} />
              <stop offset="100%" stopColor={accentDark} />
            </linearGradient>

            <radialGradient
              id={faceRadialId}
              cx="74%"
              cy="16%"
              r="62%"
              fx="78%"
              fy="12%"
              gradientUnits="objectBoundingBox"
            >
              <stop offset="0%" stopColor={accentLight} stopOpacity="0.58" />
              <stop offset="55%" stopColor={accentMid} stopOpacity="0.16" />
              <stop offset="100%" stopColor={accentDark} stopOpacity="0" />
            </radialGradient>

            <filter
              id={specularFilterId}
              x="-5%"
              y="-10%"
              width="110%"
              height="120%"
              colorInterpolationFilters="sRGB"
            >
              <feGaussianBlur in="SourceAlpha" stdDeviation="2.4" result="blurred" />
              <feOffset in="blurred" dx="-2.2" dy="2.2" result="shifted" />
              <feComposite in="SourceAlpha" in2="shifted" operator="out" result="innerRim" />
              <feFlood floodColor={accentLight} floodOpacity="0.65" result="rimColor" />
              <feComposite in="rimColor" in2="innerRim" operator="in" result="softSpecularRim" />
              <feMerge>
                <feMergeNode in="SourceGraphic" />
                <feMergeNode in="softSpecularRim" />
              </feMerge>
            </filter>
          </defs>

          <g data-extrusion-layers="true">
            {extrusionLayers.map((layer) => (
              <use
                key={layer.step}
                href={`#${glyphsId}`}
                transform={`translate(${layer.dx} ${layer.dy})`}
                fill={layer.fill}
              />
            ))}
          </g>

          <g filter={`url(#${specularFilterId})`}>
            <use href={`#${glyphsId}`} fill={`url(#${faceLinearId})`} />
            <use href={`#${glyphsId}`} fill={`url(#${faceRadialId})`} />
          </g>
        </svg>
      </div>

      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          background: 'linear-gradient(to bottom, transparent 40%, rgba(0, 0, 0, 0.45) 100%)',
        }}
      />
    </div>
  );
}

export default HomeFooterWordmark;
