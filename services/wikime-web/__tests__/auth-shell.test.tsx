import React from 'react';
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthCard, AuthCardFooter, AuthCardLogo } from '@/components/auth/AuthCard';
import { AuthDotBackground } from '@/components/auth/AuthDotBackground';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import type { AuthCapabilitiesDTO } from '@/lib/dtos';

function createMock2DContext(canvas: HTMLCanvasElement) {
  return {
    canvas,
    fillStyle: '',
    clearRect: vi.fn(),
    beginPath: vi.fn(),
    rect: vi.fn(),
    fill: vi.fn(),
    setTransform: vi.fn(),
  } as unknown as CanvasRenderingContext2D;
}

describe('AuthDotBackground', () => {
  const originalDevicePixelRatio = window.devicePixelRatio;
  const originalInnerWidth = window.innerWidth;
  const originalInnerHeight = window.innerHeight;
  const originalMatchMedia = window.matchMedia;
  const originalVisibilityStateDescriptor = Object.getOwnPropertyDescriptor(
    document,
    'visibilityState',
  );

  beforeEach(() => {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: 'visible',
    });
  });

  afterEach(() => {
    Object.defineProperty(window, 'devicePixelRatio', {
      configurable: true,
      writable: true,
      value: originalDevicePixelRatio,
    });
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      writable: true,
      value: originalInnerWidth,
    });
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      writable: true,
      value: originalInnerHeight,
    });
    window.matchMedia = originalMatchMedia;
    if (originalVisibilityStateDescriptor) {
      Object.defineProperty(document, 'visibilityState', originalVisibilityStateDescriptor);
    } else {
      delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
    }
    vi.restoreAllMocks();
  });

  it('renders decorative container with aria-hidden="true" and pointer-events-none', () => {
    render(<AuthDotBackground />);

    const background = screen.getByTestId('auth-dot-background');
    expect(background).toHaveAttribute('aria-hidden', 'true');
    expect(background).toHaveClass('pointer-events-none');
  });

  it('sets .wm-auth-dot-fallback and data-canvas-fallback="true" when canvas.getContext returns null', () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);

    render(<AuthDotBackground />);

    const background = screen.getByTestId('auth-dot-background');
    expect(background).toHaveClass('wm-auth-dot-fallback');
    expect(background).toHaveAttribute('data-canvas-fallback', 'true');
  });

  it('caps DPR at <= 2, animates via requestAnimationFrame, pauses when hidden, and cleans up on unmount', () => {
    Object.defineProperty(window, 'devicePixelRatio', {
      configurable: true,
      writable: true,
      value: 3,
    });
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      writable: true,
      value: 800,
    });
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      writable: true,
      value: 600,
    });

    const mockCtxMap = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
      this: HTMLCanvasElement,
      contextId: string,
    ) {
      if (contextId !== '2d') return null;
      let ctx = mockCtxMap.get(this);
      if (!ctx) {
        ctx = createMock2DContext(this);
        mockCtxMap.set(this, ctx);
      }
      return ctx;
    } as typeof HTMLCanvasElement.prototype.getContext);

    const mediaAddListener = vi.fn();
    const mediaRemoveListener = vi.fn();
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: mediaAddListener,
      removeEventListener: mediaRemoveListener,
      dispatchEvent: vi.fn(),
    }));

    let nextRafId = 1;
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => nextRafId++);
    const cancelRafSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    const windowRemoveSpy = vi.spyOn(window, 'removeEventListener');
    const documentRemoveSpy = vi.spyOn(document, 'removeEventListener');
    const resizeDisconnectSpy = vi.spyOn(window.ResizeObserver.prototype, 'disconnect');

    const { container, unmount } = render(<AuthDotBackground />);
    const canvas = container.querySelector('canvas');
    expect(canvas).not.toBeNull();

    const ctx = canvas ? mockCtxMap.get(canvas) : undefined;
    expect(ctx).toBeDefined();

    // DPR is capped at 2 (800 * 2 = 1600, 600 * 2 = 1200) rather than 3 (2400 x 1800)
    expect(canvas?.width).toBe(1600);
    expect(canvas?.height).toBe(1200);
    expect(ctx?.setTransform).toHaveBeenCalledWith(2, 0, 0, 2, 0, 0);

    // Schedules requestAnimationFrame under normal motion
    expect(rafSpy).toHaveBeenCalledTimes(1);

    // Pauses when document becomes hidden
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: 'hidden',
    });
    document.dispatchEvent(new Event('visibilitychange'));

    expect(cancelRafSpy).toHaveBeenCalledWith(1);
    expect(rafSpy).toHaveBeenCalledTimes(1);

    // Resumes when document becomes visible again
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: 'visible',
    });
    document.dispatchEvent(new Event('visibilitychange'));

    expect(rafSpy).toHaveBeenCalledTimes(2);

    // Unmount cancels active rAF and removes all listeners/observers
    unmount();

    expect(cancelRafSpy).toHaveBeenCalledWith(2);
    expect(resizeDisconnectSpy).toHaveBeenCalledTimes(1);
    expect(windowRemoveSpy).toHaveBeenCalledWith('resize', expect.any(Function));
    expect(documentRemoveSpy).toHaveBeenCalledWith('visibilitychange', expect.any(Function));
    expect(mediaRemoveListener).toHaveBeenCalledWith('change', expect.any(Function));
  });

  it('renders static dots without scheduling requestAnimationFrame when prefers-reduced-motion is reduce', () => {
    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      writable: true,
      value: 320,
    });
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      writable: true,
      value: 240,
    });

    const mockCtxMap = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
      this: HTMLCanvasElement,
      contextId: string,
    ) {
      if (contextId !== '2d') return null;
      let ctx = mockCtxMap.get(this);
      if (!ctx) {
        ctx = createMock2DContext(this);
        mockCtxMap.set(this, ctx);
      }
      return ctx;
    } as typeof HTMLCanvasElement.prototype.getContext);

    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 1);

    const { container } = render(<AuthDotBackground />);
    const canvas = container.querySelector('canvas');
    const ctx = canvas ? mockCtxMap.get(canvas) : undefined;

    expect(rafSpy).not.toHaveBeenCalled();
    expect(ctx?.clearRect).toHaveBeenCalled();
    expect(ctx?.rect).toHaveBeenCalled();
    expect(ctx?.fill).toHaveBeenCalled();
  });
});

describe('AuthCard, AuthCardLogo, and AuthCardFooter', () => {
  it('renders max-w-[400px] #121212 card, WikiMeMark inside 44px circle, Back to WikiMe link, and no placeholder links', () => {
    const { container } = render(
      <AuthCard>
        <AuthCardLogo />
        <p>Card body</p>
        <AuthCardFooter />
      </AuthCard>,
    );

    const card = container.firstElementChild;
    expect(card).toHaveClass('max-w-[400px]', 'bg-[#121212]');

    const svg = container.querySelector('svg');
    expect(svg).toBeInTheDocument();
    expect(svg?.parentElement).toHaveClass('w-11', 'h-11', 'rounded-full');

    const backLink = screen.getByRole('link', { name: /back to wikime/i });
    expect(backLink).toHaveAttribute('href', '/');

    expect(screen.queryByText(/vercel/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /terms/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /privacy/i })).not.toBeInTheDocument();
    expect(container.querySelectorAll('a[href="#"]')).toHaveLength(0);
  });
});

describe('SocialAuthButtons', () => {
  it('renders horizontal separator above Continue with Google when Google is enabled', () => {
    const capabilities: AuthCapabilitiesDTO = {
      email_signup: { enabled: true },
      oauth: {
        google: { enabled: true },
        github: { enabled: false },
      },
    };

    render(<SocialAuthButtons capabilities={capabilities} onNavigate={vi.fn()} />);

    const separator = screen.getByRole('separator');
    const googleButton = screen.getByRole('button', { name: /continue with google/i });

    expect(separator).toBeInTheDocument();
    expect(googleButton).toBeInTheDocument();
    expect(
      separator.compareDocumentPosition(googleButton) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('renders neither separator nor button when oauth.google.enabled is false', () => {
    const capabilities: AuthCapabilitiesDTO = {
      email_signup: { enabled: true },
      oauth: {
        google: { enabled: false },
        github: { enabled: false },
      },
    };

    const { container } = render(
      <SocialAuthButtons capabilities={capabilities} onNavigate={vi.fn()} />,
    );

    expect(screen.queryByRole('separator')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue with google/i })).not.toBeInTheDocument();
    expect(container).toBeEmptyDOMElement();
  });
});
