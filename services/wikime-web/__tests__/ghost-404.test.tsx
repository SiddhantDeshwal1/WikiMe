import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import AppNotFound from '@/app/not-found';
import { NotFound } from '@/components/ui/page-404';

describe('NotFound (page-404)', () => {
  it('renders white full-viewport Arvo layout, local caveman GIF, and zero external CDN links', () => {
    const { container } = render(<NotFound />);

    const pageRoot = container.firstElementChild;
    expect(pageRoot).not.toBeNull();
    expect(pageRoot).toHaveClass('bg-white', 'min-h-screen', 'w-full', 'overflow-x-clip');
    expect(pageRoot?.className).toContain('--font-arvo');

    const h1 = screen.getByRole('heading', { level: 1, name: '404' });
    expect(h1).toBeInTheDocument();

    const h2 = screen.getByRole('heading', { level: 2, name: "Look like you're lost" });
    expect(h2).toBeInTheDocument();

    expect(screen.getByText('the page you are looking for not available!')).toBeInTheDocument();

    const illustration = screen.getByTestId('not-found-illustration');
    expect(illustration).toHaveStyle({
      backgroundImage: "url('/images/404-caveman.gif')",
    });
    expect(container.innerHTML).not.toContain('cdn.dribbble.com');
    expect(container.innerHTML).not.toContain('cdn.21st.dev');
  });

  it('links "Go to Home" strictly to "/" with exact #39ac31 CTA styling', () => {
    render(<NotFound />);

    const link = screen.getByRole('link', { name: 'Go to Home' });
    expect(link).toHaveAttribute('href', '/');
    expect(link).toHaveClass('bg-[#39ac31]', 'text-white', 'focus-visible:ring-2');
  });
});

describe('AppNotFound (app/not-found.tsx)', () => {
  it('renders the Page404 NotFound component cleanly', () => {
    const { container } = render(<AppNotFound />);

    expect(container.firstElementChild).toHaveClass('bg-white');
    expect(screen.getByRole('heading', { level: 1, name: '404' })).toBeVisible();
    expect(screen.getByRole('heading', { level: 2, name: "Look like you're lost" })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Go to Home' })).toHaveAttribute('href', '/');
  });
});
