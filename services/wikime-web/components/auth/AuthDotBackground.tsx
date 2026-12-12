'use client';

import { useEffect, useRef, useState } from 'react';

import { cn } from '@/lib/utils';

const STEP = 10;
const DOT = 3;
const PHI = 1.6180339887498948;
const FREQUENCY = 5.0;
const SPEED_FACTOR = 3.0;
const FRAME_INTERVAL_MS = 1000 / 30;
const REDUCED_MOTION_ELAPSED_SEC = 10;

// Weighted opacity palette matching the shader uniform:
// [0.3, 0.3, 0.3, 0.5, 0.5, 0.5, 0.8, 0.8, 0.8, 1.0]
const OPACITIES = [0.3, 0.3, 0.3, 0.5, 0.5, 0.5, 0.8, 0.8, 0.8, 1.0] as const;

// Map each palette index (0..9) to a distinct base bucket (0..3)
const OPACITY_TO_BUCKET = [0, 0, 0, 1, 1, 1, 2, 2, 2, 3] as const;

// Map base bucket (0..3) to its brief 1.25x peak-glow bucket (clamped <= 1.0):
// 0 (0.3) -> 4 (0.375), 1 (0.5) -> 5 (0.625), 2 (0.8) -> 3 (1.0), 3 (1.0) -> 3 (1.0)
const GLOW_BUCKET_MAP = [4, 5, 3, 3] as const;

const BUCKET_FILL_STYLES = [
  'rgba(255, 255, 255, 0.3)',
  'rgba(255, 255, 255, 0.5)',
  'rgba(255, 255, 255, 0.8)',
  'rgba(255, 255, 255, 1)',
  'rgba(255, 255, 255, 0.375)',
  'rgba(255, 255, 255, 0.625)',
] as const;

const BUCKET_COUNT = BUCKET_FILL_STYLES.length;

interface DotGridBuffers {
  width: number;
  height: number;
  dpr: number;
  count: number;
  x: Float32Array;
  y: Float32Array;
  colSeed: Uint16Array;
  rowSeed: Uint16Array;
  introOffset: Float32Array;
  showOffset: Float32Array;
  timeBucket: Int32Array;
  baseBucket: Uint8Array;
  bucketIndices: Int32Array[];
  bucketCounts: Int32Array;
}

function cellRandom(x: number, y: number): number {
  const dx = x * PHI - x;
  const dy = y * PHI - y;
  const dist = Math.hypot(dx, dy);
  const t = Math.tan(dist * 0.5);
  if (!Number.isFinite(t)) {
    return 0;
  }
  const scaled = t * x;
  if (!Number.isFinite(scaled)) {
    return 0;
  }
  const frac = scaled - Math.floor(scaled);
  return Number.isFinite(frac) ? frac : 0;
}

function buildDotGrid(width: number, height: number, dpr: number): DotGridBuffers {
  const offsetX = Math.abs(Math.floor(((width % STEP) - DOT) * 0.5));
  const offsetY = Math.abs(Math.floor(((height % STEP) - DOT) * 0.5));
  const cols = Math.max(0, Math.ceil((width - offsetX) / STEP));
  const rows = Math.max(0, Math.ceil((height - offsetY) / STEP));
  const count = cols * rows;

  const x = new Float32Array(count);
  const y = new Float32Array(count);
  const colSeed = new Uint16Array(count);
  const rowSeed = new Uint16Array(count);
  const introOffset = new Float32Array(count);
  const showOffset = new Float32Array(count);
  const timeBucket = new Int32Array(count);
  timeBucket.fill(-1);
  const baseBucket = new Uint8Array(count);

  const bucketIndices = Array.from({ length: BUCKET_COUNT }, () => new Int32Array(count));
  const bucketCounts = new Int32Array(BUCKET_COUNT);

  const centerCol = width / (2 * STEP);
  const centerRow = height / (2 * STEP);

  let idx = 0;
  for (let row = 0; row < rows; row += 1) {
    const py = offsetY + row * STEP;
    const dy = row - centerRow;
    const rSeed = row + 1;

    for (let col = 0; col < cols; col += 1) {
      const px = offsetX + col * STEP;
      const dx = col - centerCol;
      const cSeed = col + 1;

      const show = cellRandom(cSeed, rSeed);
      const distFromCenter = Math.hypot(dx, dy);

      x[idx] = px;
      y[idx] = py;
      colSeed[idx] = cSeed;
      rowSeed[idx] = rSeed;
      showOffset[idx] = show;
      introOffset[idx] = distFromCenter * 0.01 + show * 0.15;
      idx += 1;
    }
  }

  return {
    width,
    height,
    dpr,
    count,
    x,
    y,
    colSeed,
    rowSeed,
    introOffset,
    showOffset,
    timeBucket,
    baseBucket,
    bucketIndices,
    bucketCounts,
  };
}

function renderDotGrid(
  ctx: CanvasRenderingContext2D,
  grid: DotGridBuffers,
  elapsedSec: number,
): void {
  ctx.clearRect(0, 0, grid.width, grid.height);

  const {
    count,
    x,
    y,
    colSeed,
    rowSeed,
    introOffset,
    showOffset,
    timeBucket,
    baseBucket,
    bucketIndices,
    bucketCounts,
  } = grid;

  bucketCounts.fill(0);

  const scaledTime = elapsedSec * SPEED_FACTOR;
  const baseTime = elapsedSec / FREQUENCY + FREQUENCY;

  for (let i = 0; i < count; i += 1) {
    const intro = introOffset[i];
    if (scaledTime < intro) {
      continue;
    }

    const tb = Math.floor(baseTime + showOffset[i]);
    if (tb !== timeBucket[i]) {
      timeBucket[i] = tb;
      const rand = cellRandom(colSeed[i] * tb + 1, rowSeed[i] * tb + 1);
      const paletteIndex = Math.min(OPACITIES.length - 1, Math.floor(rand * OPACITIES.length));
      baseBucket[i] = OPACITY_TO_BUCKET[paletteIndex];
    }

    let bucket = baseBucket[i];
    if (scaledTime < intro + 0.1) {
      bucket = GLOW_BUCKET_MAP[bucket];
    }

    const pos = bucketCounts[bucket];
    bucketIndices[bucket][pos] = i;
    bucketCounts[bucket] = pos + 1;
  }

  for (let b = 0; b < BUCKET_COUNT; b += 1) {
    const bucketSize = bucketCounts[b];
    if (bucketSize === 0) {
      continue;
    }

    ctx.fillStyle = BUCKET_FILL_STYLES[b];
    ctx.beginPath();
    const indices = bucketIndices[b];
    for (let k = 0; k < bucketSize; k += 1) {
      const i = indices[k];
      ctx.rect(x[i], y[i], DOT, DOT);
    }
    ctx.fill();
  }
}

export function AuthDotBackground() {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const startTimeRef = useRef<number>(0);
  const lastFrameTimeRef = useRef<number>(0);
  const pausedAtRef = useRef<number | null>(null);
  const reducedMotionRef = useRef<boolean>(false);
  const gridRef = useRef<DotGridBuffers | null>(null);

  const [isCanvasFallback, setIsCanvasFallback] = useState(false);

  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) {
      return;
    }

    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext('2d');
    } catch {
      ctx = null;
    }

    if (!ctx) {
      setIsCanvasFallback(true);
      return;
    }

    const mediaQuery =
      typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null;
    reducedMotionRef.current = Boolean(mediaQuery?.matches);

    const stopAnimation = () => {
      if (rafIdRef.current !== null) {
        window.cancelAnimationFrame(rafIdRef.current);
        rafIdRef.current = null;
      }
    };

    const getCurrentElapsedSec = () => {
      if (reducedMotionRef.current) {
        return REDUCED_MOTION_ELAPSED_SEC;
      }
      const refNow = pausedAtRef.current ?? performance.now();
      return Math.max(0, (refNow - startTimeRef.current) / 1000);
    };

    const syncGridToContainer = () => {
      const rect = container.getBoundingClientRect();
      const width = container.clientWidth || Math.round(rect.width) || window.innerWidth;
      const height = container.clientHeight || Math.round(rect.height) || window.innerHeight;
      if (width <= 0 || height <= 0) {
        return;
      }

      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const current = gridRef.current;
      if (current && current.width === width && current.height === height && current.dpr === dpr) {
        return;
      }

      canvas.width = Math.max(1, Math.floor(width * dpr));
      canvas.height = Math.max(1, Math.floor(height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      gridRef.current = buildDotGrid(width, height, dpr);
    };

    const drawStaticOrCurrent = (elapsedSec: number) => {
      if (!gridRef.current) {
        syncGridToContainer();
      }
      if (gridRef.current) {
        renderDotGrid(ctx, gridRef.current, elapsedSec);
      }
    };

    const tick = (now: number) => {
      rafIdRef.current = null;
      if (reducedMotionRef.current || document.visibilityState === 'hidden') {
        return;
      }

      if (lastFrameTimeRef.current === 0 || now - lastFrameTimeRef.current >= FRAME_INTERVAL_MS) {
        lastFrameTimeRef.current = now;
        const elapsedSec = Math.max(0, (now - startTimeRef.current) / 1000);
        if (gridRef.current) {
          renderDotGrid(ctx, gridRef.current, elapsedSec);
        }
      }

      rafIdRef.current = window.requestAnimationFrame(tick);
    };

    const startAnimation = () => {
      if (
        reducedMotionRef.current ||
        document.visibilityState === 'hidden' ||
        rafIdRef.current !== null
      ) {
        return;
      }
      lastFrameTimeRef.current = 0;
      rafIdRef.current = window.requestAnimationFrame(tick);
    };

    const handleResize = () => {
      syncGridToContainer();
      if (reducedMotionRef.current || document.visibilityState === 'hidden') {
        drawStaticOrCurrent(getCurrentElapsedSec());
      } else if (gridRef.current) {
        renderDotGrid(ctx, gridRef.current, getCurrentElapsedSec());
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        pausedAtRef.current = performance.now();
        stopAnimation();
      } else {
        if (pausedAtRef.current !== null) {
          startTimeRef.current += performance.now() - pausedAtRef.current;
          pausedAtRef.current = null;
        }
        if (reducedMotionRef.current) {
          drawStaticOrCurrent(REDUCED_MOTION_ELAPSED_SEC);
        } else {
          startAnimation();
        }
      }
    };

    const handleMotionChange = (event: MediaQueryListEvent) => {
      reducedMotionRef.current = event.matches;
      if (event.matches) {
        stopAnimation();
        drawStaticOrCurrent(REDUCED_MOTION_ELAPSED_SEC);
      } else {
        startTimeRef.current = performance.now();
        pausedAtRef.current = document.visibilityState === 'hidden' ? startTimeRef.current : null;
        if (document.visibilityState !== 'hidden') {
          startAnimation();
        }
      }
    };

    startTimeRef.current = performance.now();
    pausedAtRef.current = document.visibilityState === 'hidden' ? startTimeRef.current : null;

    syncGridToContainer();

    if (reducedMotionRef.current) {
      drawStaticOrCurrent(REDUCED_MOTION_ELAPSED_SEC);
    } else if (document.visibilityState === 'hidden') {
      drawStaticOrCurrent(0);
    } else {
      startAnimation();
    }

    const resizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(handleResize) : null;
    resizeObserver?.observe(container);

    window.addEventListener('resize', handleResize);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    mediaQuery?.addEventListener?.('change', handleMotionChange);

    return () => {
      stopAnimation();
      resizeObserver?.disconnect();
      window.removeEventListener('resize', handleResize);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      mediaQuery?.removeEventListener?.('change', handleMotionChange);
    };
  }, []);

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      data-testid="auth-dot-background"
      data-canvas-fallback={isCanvasFallback ? 'true' : undefined}
      className={cn(
        'bg-black fixed inset-0 z-0 pointer-events-none select-none overflow-hidden',
        isCanvasFallback && 'wm-auth-dot-fallback',
      )}
    >
      <canvas ref={canvasRef} className="block h-full w-full" aria-hidden="true" />
      <div
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            'radial-gradient(circle at center, rgba(0,0,0,0.75) 0%, rgba(0,0,0,0.3) 60%, rgba(0,0,0,0) 100%)',
        }}
      />
    </div>
  );
}
