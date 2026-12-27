import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Gauge, getUsageLimitColor, resolveTokenLimitWindows } from '@/components/ui/gauge';
import { RateLimitMeter } from '@/components/ui/rate-limit-meter';
import { PromptInput } from '@/components/ui/ai-chat-input';

describe('RateLimitMeter', () => {
  it('renders ARIA meter attributes, large remaining tokens, and reset relative time', () => {
    const now = new Date('2026-12-13T12:00:00Z');
    const resetAt = new Date('2026-12-13T14:30:00Z');

    const { container } = render(
      <RateLimitMeter
        label="5-hour limit"
        limit={50_000}
        remaining={40_000}
        resetAt={resetAt}
        windowSeconds={5 * 60 * 60}
        now={now}
        remainingLabel="tokens left"
      />,
    );

    const card = container.querySelector('[data-slot="rate-limit-meter"]');
    expect(card).not.toBeNull();
    expect(card).toHaveAttribute('data-exhausted', 'false');

    const meter = screen.getByRole('meter', { name: '5-hour limit' });
    expect(meter).toHaveAttribute('aria-valuemin', '0');
    expect(meter).toHaveAttribute('aria-valuemax', '50000');
    expect(meter).toHaveAttribute('aria-valuenow', '40000');
    const fill = meter.firstElementChild as HTMLElement;
    expect(fill).toHaveStyle({ width: '80%', background: 'var(--green)' });

    expect(screen.getByText('5-hour limit')).toBeInTheDocument();
    expect(screen.getByText('40,000')).toBeInTheDocument();
    expect(screen.getByText(/50,000/)).toBeInTheDocument();
    expect(screen.getByText(/tokens left/)).toBeInTheDocument();
    expect(card).toHaveTextContent('resets in 2h 30m');
  });

  it('displays amber tone and burn-rate projection warning when running out before reset', () => {
    const now = new Date('2026-12-13T12:00:00Z');
    const resetAt = new Date('2026-12-13T12:30:00Z'); // 30m remaining of 60m window (30m elapsed)

    const { container } = render(
      <RateLimitMeter
        label="5-hour limit"
        limit={1_000}
        remaining={200}
        resetAt={resetAt}
        windowSeconds={3_600}
        now={now}
      />,
    );

    const card = container.querySelector('[data-slot="rate-limit-meter"]');
    // 800 used in 30m across 50% elapsed window => 800 / 0.5 = 1600 > 1000
    const meter = screen.getByRole('meter', { name: '5-hour limit' });
    const fill = meter.firstElementChild as HTMLElement;
    expect(fill).toHaveStyle({ width: '20%', background: 'var(--amber)' });
    expect(card).toHaveTextContent('resets in 30m');
    expect(
      screen.getByText('On the current rate this window runs out before it resets.'),
    ).toBeInTheDocument();
  });

  it('marks exhausted state and displays Quota exhausted when remaining is 0', () => {
    const now = new Date('2026-12-13T12:00:00Z');
    const resetAt = new Date('2026-12-13T12:45:00Z');

    const { container } = render(
      <RateLimitMeter
        label="Weekly limit"
        limit={500_000}
        remaining={0}
        resetAt={resetAt}
        windowSeconds={7 * 24 * 60 * 60}
        now={now}
      />,
    );

    const card = container.querySelector('[data-slot="rate-limit-meter"]');
    expect(card).toHaveAttribute('data-exhausted', 'true');

    const meter = screen.getByRole('meter', { name: 'Weekly limit' });
    expect(meter).toHaveAttribute('aria-valuenow', '0');
    const fill = meter.firstElementChild as HTMLElement;
    expect(fill).toHaveStyle({ width: '0%', background: 'var(--destructive)' });

    expect(screen.getByText('Quota exhausted')).toBeInTheDocument();
    expect(card).toHaveTextContent('resets in 45m');
  });
});

describe('Gauge & getUsageLimitColor', () => {
  it('transitions colors cleanly from green -> blue -> yellow -> red by remaining percentage', () => {
    expect(getUsageLimitColor(100)).toBe('#22c55e');
    expect(getUsageLimitColor(76)).toBe('#22c55e');

    expect(getUsageLimitColor(75)).toBe('#3b82f6');
    expect(getUsageLimitColor(51)).toBe('#3b82f6');

    expect(getUsageLimitColor(50)).toBe('#f59e0b');
    expect(getUsageLimitColor(26)).toBe('#f59e0b');

    expect(getUsageLimitColor(25)).toBe('#dc2626');
    expect(getUsageLimitColor(0)).toBe('#dc2626');
    expect(getUsageLimitColor(-5)).toBe('#dc2626');
    expect(getUsageLimitColor(Number.NaN)).toBe('#dc2626');
  });

  it.each([
    { value: 90, expectedStroke: '#22c55e', expectedCircles: 1 }, // secondary arc <= 0 when value >= 100 - 2*gapPercent
    { value: 65, expectedStroke: '#3b82f6', expectedCircles: 2 },
    { value: 40, expectedStroke: '#f59e0b', expectedCircles: 2 },
    { value: 15, expectedStroke: '#dc2626', expectedCircles: 2 },
  ])(
    'renders SVG Gauge without slider controls for $value% ($expectedStroke)',
    ({ value, expectedStroke, expectedCircles }) => {
      const { container } = render(<Gauge value={value} showValue />);

      expect(container.querySelector('input[type="range"]')).toBeNull();
      expect(screen.queryByRole('slider')).toBeNull();

      const gauge = container.querySelector('[data-slot="gauge"]');
      expect(gauge).toHaveAttribute('data-value', String(value));
      expect(screen.getByText(String(value))).toBeInTheDocument();
      expect(screen.queryByText(`${value}%`)).not.toBeInTheDocument();

      const svg = gauge?.querySelector('svg');
      expect(svg).not.toBeNull();
      const circles = svg?.querySelectorAll('circle') ?? [];
      expect(circles.length).toBe(expectedCircles);
      const primaryCircle = circles[circles.length - 1] as SVGCircleElement;
      expect(primaryCircle.style.stroke).toBe(expectedStroke);
    },
  );

  it('resolves 5-hour and weekly windows from DTO or fallback usage fields', () => {
    const now = new Date('2026-12-13T12:00:00Z');
    const fallback = resolveTokenLimitWindows(
      {
        period_days: 30,
        start_date: '2026-11-14',
        end_date: '2026-12-13',
        total_tokens: 15_000,
        prompt_tokens: 10_000,
        completion_tokens: 5_000,
        total_requests: 12,
        active_days: 2,
        today_tokens: 10_000,
        last_30_days_tokens: 15_000,
        days: [
          {
            date: '2026-12-12',
            count: 5_000,
            prompt_tokens: 3_000,
            completion_tokens: 2_000,
            request_count: 4,
          },
          {
            date: '2026-12-13',
            count: 10_000,
            prompt_tokens: 7_000,
            completion_tokens: 3_000,
            request_count: 8,
          },
        ],
      },
      now,
    );

    expect(fallback.fiveHour.remaining).toBe(40_000);
    expect(fallback.fiveHour.percentRemaining).toBe(80);
    expect(fallback.fiveHour.color).toBe('#22c55e');

    expect(fallback.weekly.remaining).toBe(485_000);
    expect(fallback.weekly.percentRemaining).toBe(97);
    expect(fallback.weekly.color).toBe('#22c55e');

    const fromDto = resolveTokenLimitWindows(
      {
        period_days: 30,
        start_date: '2026-11-14',
        end_date: '2026-12-13',
        total_tokens: 0,
        prompt_tokens: 0,
        completion_tokens: 0,
        total_requests: 0,
        active_days: 0,
        today_tokens: 0,
        last_30_days_tokens: 0,
        days: [],
        five_hour_limit: {
          limit: 10_000,
          used: 8_000,
          remaining: 2_000,
          percent_remaining: 20,
          window_seconds: 18_000,
          reset_at: '2026-12-13T15:00:00Z',
        },
        weekly_limit: {
          limit: 100_000,
          used: 60_000,
          remaining: 40_000,
          percent_remaining: 40,
          window_seconds: 604_800,
          reset_at: '2026-12-14T00:00:00Z',
        },
      },
      now,
    );

    expect(fromDto.fiveHour.color).toBe('#dc2626');
    expect(fromDto.weekly.color).toBe('#f59e0b');
  });
});

describe('PromptInput MicIcon thin stroke', () => {
  it('renders MicIcon with thin strokeWidth="1.4" in idle voice mode', () => {
    render(<PromptInput />);

    const voiceBtn = screen.getByRole('button', { name: 'Use voice input' });
    const micRect = voiceBtn.querySelector('svg rect[rx="2.25"]');
    expect(micRect).not.toBeNull();
    expect(micRect).toHaveAttribute('stroke-width', '1.4');

    const micSvg = micRect?.closest('svg');
    const micPath = micSvg?.querySelector('path');
    expect(micPath).not.toBeNull();
    expect(micPath).toHaveAttribute('stroke-width', '1.4');
  });
});
