import '@testing-library/jest-dom/vitest';
import { vi } from 'vitest';

type GoogleFontOptions = {
  variable?: string;
};

const createGoogleFontMock = () => (options?: GoogleFontOptions) => ({
  className: 'font-mock',
  variable: options?.variable ?? '--font-mock',
});

vi.mock('next/font/google', () => ({
  Signika: createGoogleFontMock(),
  DM_Sans: createGoogleFontMock(),
  Newsreader: createGoogleFontMock(),
  Inter: createGoogleFontMock(),
  IBM_Plex_Sans: createGoogleFontMock(),
  IBM_Plex_Mono: createGoogleFontMock(),
}));

vi.mock('next/font/local', () => ({
  default: createGoogleFontMock(),
}));

if (typeof window !== 'undefined') {
  if (typeof window.ResizeObserver === 'undefined') {
    class ResizeObserverMock implements ResizeObserver {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    }
    window.ResizeObserver = ResizeObserverMock;
  }

  if (typeof window.IntersectionObserver === 'undefined') {
    class IntersectionObserverMock implements IntersectionObserver {
      readonly root: Element | Document | null = null;
      readonly rootMargin: string = '';
      readonly thresholds: ReadonlyArray<number> = [];
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): IntersectionObserverEntry[] {
        return [];
      }
    }
    window.IntersectionObserver = IntersectionObserverMock;
  }

  if (typeof window.matchMedia === 'undefined') {
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      configurable: true,
      value: (query: string): MediaQueryList => ({
        matches: false,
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

  if (typeof URL !== 'undefined') {
    if (typeof URL.createObjectURL === 'undefined') {
      Object.defineProperty(URL, 'createObjectURL', {
        writable: true,
        configurable: true,
        value: () => 'blob:mock',
      });
    }
    if (typeof URL.revokeObjectURL === 'undefined') {
      Object.defineProperty(URL, 'revokeObjectURL', {
        writable: true,
        configurable: true,
        value: () => {},
      });
    }
  }

  if (typeof HTMLCanvasElement !== 'undefined') {
    const originalGetContext = HTMLCanvasElement.prototype.getContext;
    const createCanvas2DContextMock = (canvas: HTMLCanvasElement): CanvasRenderingContext2D => {
      const noop = () => {};
      const context = {
        canvas,
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '10px sans-serif',
        textAlign: 'start' as CanvasTextAlign,
        textBaseline: 'alphabetic' as CanvasTextBaseline,
        globalAlpha: 1,
        globalCompositeOperation: 'source-over' as GlobalCompositeOperation,
        save: noop,
        restore: noop,
        scale: noop,
        rotate: noop,
        translate: noop,
        transform: noop,
        setTransform: noop,
        resetTransform: noop,
        clearRect: noop,
        fillRect: noop,
        strokeRect: noop,
        beginPath: noop,
        closePath: noop,
        moveTo: noop,
        lineTo: noop,
        arc: noop,
        fill: noop,
        stroke: noop,
        clip: noop,
        rect: noop,
        fillText: noop,
        strokeText: noop,
        measureText: (text: string): TextMetrics => ({ width: text.length * 6 }) as TextMetrics,
        createLinearGradient: (): CanvasGradient => ({ addColorStop: noop }) as CanvasGradient,
        createRadialGradient: (): CanvasGradient => ({ addColorStop: noop }) as CanvasGradient,
        getImageData: (_sx: number, _sy: number, sw: number, sh: number): ImageData =>
          ({
            data: new Uint8ClampedArray(Math.max(0, sw * sh * 4)),
            width: sw,
            height: sh,
            colorSpace: 'srgb',
          }) as ImageData,
        putImageData: noop,
        drawImage: noop,
      };
      return context as unknown as CanvasRenderingContext2D;
    };

    HTMLCanvasElement.prototype.getContext = function getContext(
      this: HTMLCanvasElement,
      contextId: string,
      options?: unknown,
    ) {
      if (contextId === '2d') {
        // Return the lightweight 2D mock directly in jsdom to avoid stderr "Not implemented" noise.
        return createCanvas2DContextMock(this);
      }
      const existing = originalGetContext.call(
        this,
        contextId as '2d',
        options as CanvasRenderingContext2DSettings,
      );
      return existing ?? null;
    } as typeof HTMLCanvasElement.prototype.getContext;
  }
}
