'use client';

import * as React from 'react';
import { cn } from '@/lib/utils';
import type { TokenLimitWindowDTO, TokenUsageResponseDTO } from '@/lib/dtos';

export const DEFAULT_5H_TOKEN_LIMIT = 50_000;
export const DEFAULT_WEEKLY_TOKEN_LIMIT = 500_000;

export function getUsageLimitColor(percentRemaining: number): string {
  const clamped = Number.isFinite(percentRemaining)
    ? Math.max(0, Math.min(100, percentRemaining))
    : 0;
  if (clamped > 75) return '#22c55e';
  if (clamped > 50) return '#3b82f6';
  if (clamped > 25) return '#f59e0b';
  return '#dc2626';
}

export interface ResolvedLimitWindow {
  limit: number;
  used: number;
  remaining: number;
  windowSeconds: number;
  resetAt: Date;
  percentRemaining: number;
  percentUsed: number;
  color: string;
}

export interface ResolvedTokenLimitWindows {
  fiveHour: ResolvedLimitWindow;
  weekly: ResolvedLimitWindow;
}

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function resolveFromDTO(dto: TokenLimitWindowDTO): ResolvedLimitWindow {
  const limit = Math.max(1, dto.limit);
  const used = Math.max(0, dto.used);
  const remaining = Math.max(0, Math.min(limit, dto.remaining));
  const percentRemaining = clampPercent(dto.percent_remaining);
  return {
    limit,
    used,
    remaining,
    windowSeconds: Math.max(1, dto.window_seconds),
    resetAt: new Date(dto.reset_at),
    percentRemaining,
    percentUsed: clampPercent(100 - percentRemaining),
    color: getUsageLimitColor(percentRemaining),
  };
}

/**
 * Resolves 5-hour and weekly token usage windows from API DTO fields when available,
 * falling back cleanly to `today_tokens` and the trailing 7 entries of `days`.
 */
export function resolveTokenLimitWindows(
  data?: TokenUsageResponseDTO | null,
  now?: Date,
): ResolvedTokenLimitWindows {
  const effectiveNow = now ?? new Date();

  let fiveHour: ResolvedLimitWindow;
  if (data?.five_hour_limit) {
    fiveHour = resolveFromDTO(data.five_hour_limit);
  } else {
    const limit = DEFAULT_5H_TOKEN_LIMIT;
    const used = Math.max(0, data?.today_tokens ?? 0);
    const remaining = Math.max(0, limit - used);
    const percentRemaining = clampPercent((remaining / limit) * 100);
    const windowSeconds = 5 * 60 * 60;
    const windowMs = windowSeconds * 1000;
    const resetAt = new Date((Math.floor(effectiveNow.getTime() / windowMs) + 1) * windowMs);
    fiveHour = {
      limit,
      used,
      remaining,
      windowSeconds,
      resetAt,
      percentRemaining,
      percentUsed: clampPercent(100 - percentRemaining),
      color: getUsageLimitColor(percentRemaining),
    };
  }

  let weekly: ResolvedLimitWindow;
  if (data?.weekly_limit) {
    weekly = resolveFromDTO(data.weekly_limit);
  } else {
    const limit = DEFAULT_WEEKLY_TOKEN_LIMIT;
    const trailing7Days = (data?.days ?? []).slice(-7);
    const used = Math.max(
      0,
      trailing7Days.reduce((sum, day) => sum + (Number.isFinite(day.count) ? day.count : 0), 0),
    );
    const remaining = Math.max(0, limit - used);
    const percentRemaining = clampPercent((remaining / limit) * 100);
    const windowSeconds = 7 * 24 * 60 * 60;
    const utcDay = effectiveNow.getUTCDay();
    const daysUntilMonday = utcDay === 0 ? 1 : 8 - utcDay;
    const resetAt = new Date(
      Date.UTC(
        effectiveNow.getUTCFullYear(),
        effectiveNow.getUTCMonth(),
        effectiveNow.getUTCDate() + daysUntilMonday,
        0,
        0,
        0,
        0,
      ),
    );
    weekly = {
      limit,
      used,
      remaining,
      windowSeconds,
      resetAt,
      percentRemaining,
      percentUsed: clampPercent(100 - percentRemaining),
      color: getUsageLimitColor(percentRemaining),
    };
  }

  return { fiveHour, weekly };
}

export type GaugeSize = 'xs' | 'sm' | 'md' | 'lg' | number;

export type GaugeColorThresholdMap = Record<number, string>;

export interface GaugeTransition {
  length?: number;
  delay?: number;
  step?: number;
}

export interface GaugeProps extends Omit<React.SVGAttributes<SVGSVGElement>, 'color'> {
  value: number;
  size?: GaugeSize;
  gapPercent?: number;
  strokeWidth?: number;
  equal?: boolean;
  showValue?: boolean;
  primary?: string | GaugeColorThresholdMap;
  secondary?: string | GaugeColorThresholdMap;
  transition?: GaugeTransition;
  className?: string;
}

const SIZE_MAP: Record<Exclude<GaugeSize, number>, number> = {
  xs: 24,
  sm: 32,
  md: 48,
  lg: 64,
};

function resolveStrokeColor(
  colorSpec: string | GaugeColorThresholdMap | undefined,
  percent: number,
  fallback: string,
): string {
  if (!colorSpec) return fallback;
  if (typeof colorSpec === 'string') return colorSpec;

  const thresholds = Object.keys(colorSpec)
    .map((key) => Number(key))
    .filter((n) => Number.isFinite(n))
    .sort((a, b) => a - b);

  if (thresholds.length === 0) return fallback;

  let matched = colorSpec[thresholds[0]];
  for (const threshold of thresholds) {
    if (percent >= threshold) {
      matched = colorSpec[threshold];
    }
  }
  return matched ?? fallback;
}

/**
 * Circular progress gauge with configurable arc gap, stroke width, threshold colors,
 * and OLED-tuned track contrast.
 */
export function Gauge({
  value,
  size = 'md',
  gapPercent = 5,
  strokeWidth = 10,
  equal = false,
  showValue = false,
  primary,
  secondary,
  transition,
  className,
  ...svgProps
}: GaugeProps) {
  const strokePercent = clampPercent(value);
  const pixelSize = typeof size === 'number' ? size : SIZE_MAP[size];

  const circleSize = 100;
  const radius = Math.max(1, (circleSize - strokeWidth) / 2);
  const circumference = 2 * Math.PI * radius;
  const percentToPx = circumference / 100;

  const transitionLength = transition?.length ?? 1000;
  const transitionDelay = transition?.delay ?? 0;

  const primaryStroke = resolveStrokeColor(
    primary,
    strokePercent,
    getUsageLimitColor(strokePercent),
  );
  const secondaryStroke = resolveStrokeColor(secondary, strokePercent, 'rgba(255,255,255,0.16)');

  let primaryArcPercent = strokePercent;
  let secondaryArcPercent = Math.max(0, 100 - strokePercent - 2 * gapPercent);
  let secondaryRotationDeg = -90 + (strokePercent > 0 ? (strokePercent + gapPercent) * 3.6 : 0);

  if (equal) {
    const halfSpan = Math.max(0, 50 - gapPercent);
    primaryArcPercent = (strokePercent / 100) * halfSpan;
    secondaryArcPercent = halfSpan;
    secondaryRotationDeg = 90;
  } else if (strokePercent === 0) {
    secondaryArcPercent = 100;
    secondaryRotationDeg = -90;
  } else if (strokePercent >= 100 - gapPercent * 2) {
    secondaryArcPercent = Math.max(0, 100 - strokePercent - gapPercent * 2);
  }

  const primaryDashArray = `${primaryArcPercent * percentToPx} ${circumference}`;
  const secondaryDashArray = `${secondaryArcPercent * percentToPx} ${circumference}`;

  const transitionStyle = `stroke-dasharray ${transitionLength}ms ease ${transitionDelay}ms, stroke ${transitionLength}ms ease ${transitionDelay}ms, transform ${transitionLength}ms ease ${transitionDelay}ms`;

  const roundedPercent = Math.round(strokePercent);
  const valueFontSize =
    pixelSize <= 24
      ? roundedPercent >= 100
        ? 'text-[8px] leading-none'
        : 'text-[10px] leading-none'
      : pixelSize <= 32
        ? roundedPercent >= 100
          ? 'text-[10px] leading-none'
          : 'text-[13px] leading-none'
        : pixelSize <= 48
          ? 'text-base leading-none'
          : 'text-xl leading-none';

  return (
    <div
      className={cn('relative inline-flex shrink-0 items-center justify-center', className)}
      style={{ width: pixelSize, height: pixelSize }}
      data-slot="gauge"
      data-value={Math.round(strokePercent)}
    >
      <svg
        fill="none"
        viewBox={`0 0 ${circleSize} ${circleSize}`}
        width={pixelSize}
        height={pixelSize}
        className="size-full overflow-visible"
        aria-hidden={showValue ? 'true' : svgProps['aria-hidden']}
        {...svgProps}
      >
        {secondaryArcPercent > 0 ? (
          <circle
            cx={circleSize / 2}
            cy={circleSize / 2}
            r={radius}
            strokeLinecap="round"
            strokeLinejoin="round"
            fill="none"
            className="motion-reduce:transition-none"
            style={{
              stroke: secondaryStroke,
              strokeWidth,
              strokeDasharray: secondaryDashArray,
              transform: `rotate(${secondaryRotationDeg}deg)`,
              transformOrigin: '50% 50%',
              transition: transitionStyle,
            }}
          />
        ) : null}

        {primaryArcPercent > 0 ? (
          <circle
            cx={circleSize / 2}
            cy={circleSize / 2}
            r={radius}
            strokeLinecap="round"
            strokeLinejoin="round"
            fill="none"
            className="motion-reduce:transition-none"
            style={{
              stroke: primaryStroke,
              strokeWidth,
              strokeDasharray: primaryDashArray,
              transform: 'rotate(-90deg)',
              transformOrigin: '50% 50%',
              transition: transitionStyle,
            }}
          />
        ) : null}
      </svg>

      {showValue ? (
        <span
          className={cn(
            'pointer-events-none absolute inset-0 flex items-center justify-center font-semibold tabular-nums text-[var(--text-primary)]',
            valueFontSize,
          )}
        >
          {roundedPercent}
        </span>
      ) : null}
    </div>
  );
}

export default Gauge;
