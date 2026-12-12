import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AnimatedPrice } from '@/components/home/AnimatedPrice';
import { PricingSection } from '@/components/home/PricingSection';

function setReducedMotion(matches: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string): MediaQueryList => ({
      matches: query === '(prefers-reduced-motion: reduce)' ? matches : false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

describe('AnimatedPrice', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    setReducedMotion(false);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders screen-reader text and hides visual digit layers from assistive tech', () => {
    const { container } = render(
      <AnimatedPrice value="$1,000" srLabel="Business: $1,000 per month" direction="up" />,
    );

    expect(screen.getByText('Business: $1,000 per month')).toHaveClass('sr-only');
    const visual = container.querySelector('[aria-hidden="true"]');
    expect(visual).not.toBeNull();
    expect(visual?.textContent).toBe('$1,000');
  });

  it('keeps unchanged characters static and animates only changed characters on $1,000 -> $800', () => {
    const { container, rerender } = render(
      <AnimatedPrice value="$1,000" srLabel="$1,000 per month" direction="up" />,
    );

    rerender(<AnimatedPrice value="$800" srLabel="$800 per month" direction="down" />);

    const visual = container.querySelector('[aria-hidden="true"]');
    expect(visual).not.toBeNull();

    const inDown = visual!.querySelectorAll('.wm-home-digit-in-down');
    const outDown = visual!.querySelectorAll('.wm-home-digit-out-down');

    expect(Array.from(inDown).map((el) => el.textContent)).toEqual(['8']);
    expect(Array.from(outDown).map((el) => el.textContent)).toEqual(['1', ',', '0']);

    act(() => {
      vi.advanceTimersByTime(350);
    });

    expect(visual!.querySelectorAll('.wm-home-digit-in-down')).toHaveLength(0);
    expect(visual!.querySelectorAll('.wm-home-digit-out-down')).toHaveLength(0);
    expect(visual!.textContent).toBe('$800');
  });

  it('animates upward cleanly on $800 -> $1,000 and handles rapid toggles without stale layers', () => {
    const { container, rerender } = render(
      <AnimatedPrice value="$800" srLabel="$800 per month" direction="down" />,
    );

    rerender(<AnimatedPrice value="$1,000" srLabel="$1,000 per month" direction="up" />);

    const visual = container.querySelector('[aria-hidden="true"]')!;
    expect(
      Array.from(visual.querySelectorAll('.wm-home-digit-in-up')).map((el) => el.textContent),
    ).toEqual(['1', ',', '0']);
    expect(
      Array.from(visual.querySelectorAll('.wm-home-digit-out-up')).map((el) => el.textContent),
    ).toEqual(['8']);

    act(() => {
      vi.advanceTimersByTime(100);
    });

    rerender(<AnimatedPrice value="$800" srLabel="$800 per month" direction="down" />);
    rerender(<AnimatedPrice value="$1,000" srLabel="$1,000 per month" direction="up" />);

    act(() => {
      vi.advanceTimersByTime(350);
    });

    expect(visual.querySelectorAll('.wm-home-digit-in-up')).toHaveLength(0);
    expect(visual.querySelectorAll('.wm-home-digit-out-up')).toHaveLength(0);
    expect(visual.textContent).toBe('$1,000');
  });

  it('commits immediately without transitional digit overlays under prefers-reduced-motion', () => {
    setReducedMotion(true);

    const { container, rerender } = render(
      <AnimatedPrice value="$100" srLabel="$100 per month" direction="up" />,
    );

    rerender(<AnimatedPrice value="$80" srLabel="$80 per month" direction="down" />);

    const visual = container.querySelector('[aria-hidden="true"]')!;
    expect(visual.querySelectorAll('.wm-home-digit-in-down')).toHaveLength(0);
    expect(visual.querySelectorAll('.wm-home-digit-out-down')).toHaveLength(0);
    expect(visual.textContent).toBe('$80');
  });
});

describe('PricingSection', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    setReducedMotion(false);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders monthly illustrative pricing by default and toggles to yearly with keyboard and click', () => {
    render(<PricingSection isAuthenticated={false} />);

    expect(
      screen.getByRole('heading', { name: /Choose room for your next idea\./i }),
    ).toBeVisible();
    expect(
      screen.getByText('Illustrative pricing. Plans, limits, and billing are not yet available.'),
    ).toBeVisible();
    expect(screen.queryByText(/most popular/i)).not.toBeInTheDocument();

    const monthlyBtn = screen.getByRole('button', { name: 'Monthly' });
    const yearlyBtn = screen.getByRole('button', { name: /Yearly/i });

    expect(monthlyBtn).toHaveAttribute('aria-pressed', 'true');
    expect(yearlyBtn).toHaveAttribute('aria-pressed', 'false');

    expect(screen.getByText('Pro: $20 per month, billed monthly')).toBeInTheDocument();
    expect(screen.getByText('Pro Plus: $100 per month, billed monthly')).toBeInTheDocument();
    expect(screen.getByText('Business: $1,000 per month, billed monthly')).toBeInTheDocument();
    expect(screen.getAllByText('Billed monthly · illustrative only')).toHaveLength(3);

    fireEvent.keyDown(monthlyBtn, { key: 'ArrowRight' });
    expect(yearlyBtn).toHaveFocus();
    expect(monthlyBtn).toHaveAttribute('aria-pressed', 'false');
    expect(yearlyBtn).toHaveAttribute('aria-pressed', 'true');

    expect(screen.getByText('Pro: $16 per month, $192 billed yearly')).toBeInTheDocument();
    expect(screen.getByText('Pro Plus: $80 per month, $960 billed yearly')).toBeInTheDocument();
    expect(screen.getByText('Business: $800 per month, $9,600 billed yearly')).toBeInTheDocument();
    expect(screen.getByText('$192 billed yearly')).toBeVisible();
    expect(screen.getByText('$960 billed yearly')).toBeVisible();
    expect(screen.getByText('$9,600 billed yearly')).toBeVisible();

    fireEvent.click(monthlyBtn);
    expect(monthlyBtn).toHaveAttribute('aria-pressed', 'true');
    expect(yearlyBtn).toHaveAttribute('aria-pressed', 'false');
  });

  it('renders disabled coming-soon buttons, capabilities on every tier, and auth-aware bottom CTA', () => {
    const { rerender } = render(<PricingSection isAuthenticated={false} />);

    const cards = screen.getAllByRole('article');
    expect(cards).toHaveLength(3);

    for (const card of cards) {
      expect(within(card).getByText('WikiMe capabilities')).toBeVisible();
      const btn = within(card).getByRole('button', { name: 'Subscriptions coming soon' });
      expect(btn).toBeDisabled();
      expect(btn).toHaveAttribute('aria-disabled', 'true');
    }

    expect(screen.getByRole('link', { name: 'Get started with WikiMe' })).toHaveAttribute(
      'href',
      '/signup',
    );

    rerender(<PricingSection isAuthenticated />);
    expect(screen.getByRole('link', { name: 'Get started with WikiMe' })).toHaveAttribute(
      'href',
      '/chat',
    );
  });
});
