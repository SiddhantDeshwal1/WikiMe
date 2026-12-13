import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HomeFooter } from '@/components/home/HomeFooter';
import { HomeFooterWordmark } from '@/components/home/HomeFooterWordmark';
import { HomeNav } from '@/components/home/HomeNav';
import { HOME_FOOTER_CONFIG, scrollToHomeSection } from '@/components/home/homeConfig';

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

describe('Non-sticky HomeNav and section scroll offset', () => {
  beforeEach(() => {
    setReducedMotion(true);
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
    window.history.replaceState(null, '', '/');
  });

  it('renders HomeNav as non-sticky relative header without sticky or top-0 classes', () => {
    render(<HomeNav activeSection="features" isAuthenticated={false} />);

    const header = screen.getByRole('banner');
    expect(header).toHaveClass('relative', 'z-40', 'wm-home-in-nav');
    expect(header).not.toHaveClass('sticky');
    expect(header).not.toHaveClass('top-0');
  });

  it('uses zero offset when header is non-sticky and subtracts header height only when sticky or fixed', () => {
    const header = document.createElement('header');
    const target = document.createElement('section');
    target.id = 'pricing';
    document.body.append(header, target);

    vi.spyOn(header, 'getBoundingClientRect').mockReturnValue({
      top: 0,
      bottom: 72,
      left: 0,
      right: 1200,
      width: 1200,
      height: 72,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    vi.spyOn(target, 'getBoundingClientRect').mockReturnValue({
      top: 1200,
      bottom: 1800,
      left: 0,
      right: 1200,
      width: 1200,
      height: 600,
      x: 0,
      y: 1200,
      toJSON: () => ({}),
    });
    Object.defineProperty(document.documentElement, 'scrollHeight', {
      configurable: true,
      value: 3000,
    });

    const getComputedStyleSpy = vi.spyOn(window, 'getComputedStyle');

    // Non-sticky relative header -> offset 0 -> scrolls directly to 1200
    getComputedStyleSpy.mockImplementation((el) => {
      if (el === header) {
        return { position: 'relative' } as CSSStyleDeclaration;
      }
      return { scrollMarginTop: '96px' } as CSSStyleDeclaration;
    });
    scrollToHomeSection('pricing');
    expect(window.scrollTo).toHaveBeenLastCalledWith(0, 1200);

    // Sticky header with no scroll-margin-top -> subtracts header height (72)
    getComputedStyleSpy.mockImplementation((el) => {
      if (el === header) {
        return { position: 'sticky' } as CSSStyleDeclaration;
      }
      return { scrollMarginTop: '0px' } as CSSStyleDeclaration;
    });
    scrollToHomeSection('pricing');
    expect(window.scrollTo).toHaveBeenLastCalledWith(0, 1128);
  });
});

describe('HomeFooter & HomeFooterWordmark', () => {
  beforeEach(() => {
    setReducedMotion(true);
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, '', '/');
  });

  it('renders minimalist dark editorial footer with exact colors, 5 + 3 links, and persistent 2-col grid', () => {
    const { container } = render(<HomeFooter isAuthenticated={false} />);

    const footer = container.querySelector('footer');
    expect(footer).not.toBeNull();
    expect(footer).toHaveClass(
      'wm-footer',
      'bg-black',
      'overflow-hidden',
      'border-t',
      'border-white/[0.08]',
      'pb-0',
      '--font-footer-sans',
    );

    expect(within(footer!).getByText('wikime')).toBeInTheDocument();
    expect(
      within(footer!).getByText('Your personal second brain, built to answer.'),
    ).toBeInTheDocument();

    const nav = within(footer!).getByRole('navigation', { name: 'Footer' });
    expect(nav).toHaveClass('grid', 'grid-cols-2');

    const headings = within(nav).getAllByRole('heading', { level: 2 });
    expect(headings.map((h) => h.textContent)).toEqual(['NAVIGATION', 'WORKSPACE']);
    for (const heading of headings) {
      expect(heading).toHaveClass('uppercase', 'text-[#8A8A8E]', 'tracking-[0.18em]');
    }

    const col1Links = HOME_FOOTER_CONFIG.col1Links;
    const col2Links = HOME_FOOTER_CONFIG.col2Links;
    expect(col1Links).toHaveLength(5);
    expect(col2Links).toHaveLength(3);

    const allLinks = within(footer!).getAllByRole('link');
    expect(allLinks).toHaveLength(8);
    for (const link of allLinks) {
      expect(link.getAttribute('href')).not.toBe('#');
    }

    expect(within(nav).getByRole('link', { name: 'Features' })).toHaveAttribute(
      'href',
      '#features',
    );
    expect(within(nav).getByRole('link', { name: 'How it works' })).toHaveAttribute(
      'href',
      '#how-it-works',
    );
    expect(within(nav).getByRole('link', { name: 'Sources' })).toHaveAttribute('href', '#sources');
    expect(within(nav).getByRole('link', { name: 'Pricing' })).toHaveAttribute('href', '#pricing');
    expect(within(nav).getByRole('link', { name: 'Try WikiMe' })).toHaveAttribute('href', '/login');
    expect(within(nav).getByRole('link', { name: 'Open Chat' })).toHaveAttribute('href', '/chat');
    expect(within(nav).getByRole('link', { name: 'Create Account' })).toHaveAttribute(
      'href',
      '/signup',
    );
    expect(within(nav).getByRole('link', { name: 'Sign In' })).toHaveAttribute('href', '/login');
  });

  it('routes Try WikiMe in footer to /chat when authenticated and scrolls smoothly on section click', () => {
    const onSelectSection = vi.fn();
    const onScrollSettled = vi.fn();

    const target = document.createElement('section');
    target.id = 'pricing';
    document.body.appendChild(target);

    render(
      <HomeFooter
        isAuthenticated={true}
        onSelectSection={onSelectSection}
        onScrollSettled={onScrollSettled}
      />,
    );

    const footer = screen.getByRole('contentinfo');
    expect(within(footer).getByRole('link', { name: 'Try WikiMe' })).toHaveAttribute(
      'href',
      '/chat',
    );

    fireEvent.click(within(footer).getByRole('link', { name: 'Pricing' }));
    expect(onSelectSection).toHaveBeenCalledWith('pricing');
    expect(onScrollSettled).toHaveBeenCalled();
    expect(window.scrollTo).toHaveBeenCalled();

    target.remove();
  });

  it('omits newsletter forms, copyright strips, social links, and cookie banners', () => {
    const { container } = render(<HomeFooter isAuthenticated={false} />);
    const footer = container.querySelector('footer')!;

    expect(footer.querySelector('form')).toBeNull();
    expect(footer.querySelector('input')).toBeNull();
    expect(footer.querySelectorAll('button')).toHaveLength(0);

    const text = footer.textContent ?? '';
    expect(text).not.toMatch(/©|copyright|all rights reserved/i);
    expect(text).not.toMatch(/newsletter|subscribe|email address/i);
    expect(text).not.toMatch(/cookie|privacy policy|terms of service/i);
    expect(text).not.toMatch(/twitter|discord|linkedin|github|instagram/i);
  });

  it('renders HomeFooterWordmark as aria-hidden 3D extruded SVG with molded gradients and bottom fade', () => {
    const { container } = render(<HomeFooterWordmark />);

    const wrapper = container.firstElementChild as HTMLElement;
    expect(wrapper).toHaveAttribute('aria-hidden', 'true');
    expect(wrapper).toHaveClass('select-none', 'pointer-events-none');

    const scaleWrapper = wrapper.firstElementChild as HTMLElement;
    expect(scaleWrapper).toHaveClass(
      'w-[225vw]',
      'max-w-none',
      '-translate-x-[6%]',
      'translate-y-[34%]',
      'md:w-[94vw]',
      'md:max-w-[1440px]',
      'md:translate-x-0',
    );

    const svg = screen.getByTestId('home-footer-wordmark');
    expect(svg.querySelectorAll('[data-extrusion-layers="true"] use')).toHaveLength(24);
    expect(svg.querySelector('linearGradient')).not.toBeNull();
    expect(svg.querySelector('radialGradient')).not.toBeNull();
    expect(svg.querySelector('filter feGaussianBlur')).not.toBeNull();

    const stops = Array.from(svg.querySelectorAll('linearGradient stop')).map((s) =>
      s.getAttribute('stop-color'),
    );
    expect(stops).toEqual(['#5B9BFF', '#2563EB', '#0B226B']);

    const fadeOverlay = wrapper.lastElementChild as HTMLElement;
    expect(fadeOverlay).toHaveAttribute('aria-hidden', 'true');
    expect(fadeOverlay.getAttribute('style') ?? '').toContain(
      'linear-gradient(to bottom, transparent 40%, rgba(0, 0, 0, 0.45) 100%)',
    );
  });
});
