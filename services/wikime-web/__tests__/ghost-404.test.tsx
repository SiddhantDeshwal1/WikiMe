import React from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import AppNotFound from '@/app/not-found';
import { NotFound } from '@/components/ui/ghost-404-page';

interface MockNextImageProps extends React.ImgHTMLAttributes<HTMLImageElement> {
  src: string;
  alt: string;
  width?: number | string;
  height?: number | string;
  priority?: boolean;
}

vi.mock('next/image', () => ({
  default: ({ priority, ...props }: MockNextImageProps) => {
    void priority;
    return React.createElement('img', props);
  },
}));

describe('NotFound (ghost 404 page)', () => {
  it('renders white full-viewport layout, accessible labels, decorative ghost illustration, and local asset', () => {
    const { container } = render(<NotFound />);

    const pageRoot = container.firstElementChild;
    expect(pageRoot).not.toBeNull();
    expect(pageRoot).toHaveClass('bg-white', 'min-h-screen', 'w-full');

    const heading = screen.getByRole('heading', { level: 1, name: 'Boo! Page missing!' });
    expect(heading).toBeInTheDocument();

    expect(screen.getByText(/Whoops! This page must be a ghost/)).toBeInTheDocument();

    const srLabel = screen.getByText('404 — Page not found');
    expect(srLabel).toBeInTheDocument();
    expect(srLabel.closest('[aria-hidden="true"]')).toBeNull();

    const illustrationRow = container.querySelector('[aria-hidden="true"]');
    expect(illustrationRow).not.toBeNull();
    if (!(illustrationRow instanceof HTMLElement)) {
      throw new Error('Expected decorative illustration row element');
    }

    const numerals = within(illustrationRow).getAllByText('4');
    expect(numerals).toHaveLength(2);
    for (const numeral of numerals) {
      expect(numeral.className).toContain('--font-signika');
    }

    const ghostImage = illustrationRow.querySelector('img');
    expect(ghostImage).not.toBeNull();
    expect(ghostImage).toHaveAttribute('src', '/images/ghost-404.png');
    expect(ghostImage).toHaveAttribute('alt', '');
    expect(container.innerHTML).not.toContain('cdn.21st.dev');
  });

  it('links "Find shelter" strictly to "/" without external xubh.top link', () => {
    const { container } = render(<NotFound />);

    const link = screen.getByRole('link', { name: 'Find shelter' });
    expect(link).toHaveAttribute('href', '/');
    expect(link.getAttribute('href')).not.toContain('xubh.top');
    expect(container.innerHTML).not.toContain('xubh.top');
  });

  it('toggles "What means 404?" native disclosure cleanly on click', async () => {
    const user = userEvent.setup();
    render(<NotFound />);

    const summary = screen.getByText('What means 404?');
    const details = summary.closest('details');
    expect(details).not.toBeNull();
    if (!(details instanceof HTMLDetailsElement)) {
      throw new Error('Expected native <details> disclosure element');
    }

    const explanation = screen.getByText(
      'A 404 means this address does not point to an available page. The link may be incorrect, or the page may have moved or been removed.',
    );

    expect(details.open).toBe(false);
    expect(explanation).not.toBeVisible();

    await user.click(summary);
    expect(details.open).toBe(true);
    expect(explanation).toBeVisible();

    await user.click(summary);
    expect(details.open).toBe(false);
    expect(explanation).not.toBeVisible();
  });
});

describe('AppNotFound (app/not-found.tsx)', () => {
  it('renders the ghost NotFound component cleanly', () => {
    const { container } = render(<AppNotFound />);

    expect(container.firstElementChild).toHaveClass('bg-white');
    expect(screen.getByText('404 — Page not found')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'Boo! Page missing!' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Find shelter' })).toHaveAttribute('href', '/');
    expect(screen.getByText('What means 404?')).toBeInTheDocument();
  });
});
