import { cn } from '@/lib/utils';

export interface PlanetaryHorizonBgProps {
  className?: string;
  /** Retained for backward compatibility; static CSS backdrop requires zero animation loops. */
  paused?: boolean;
}

/**
 * Pure static CSS layered radial-gradient planetary horizon backdrop.
 * Zero SVG filters/blurs and zero infinite animations for 0% idle GPU wakeups.
 */
export function PlanetaryHorizonBg({ className, paused = false }: PlanetaryHorizonBgProps) {
  return (
    <div
      aria-hidden="true"
      data-planetary-static="true"
      data-planetary-paused={paused ? 'true' : 'false'}
      className={cn(
        'pointer-events-none select-none absolute inset-0 overflow-hidden bg-[#000000]',
        className,
      )}
    >
      {/* Outer deep-indigo atmospheric halo with soft radial opacity mask */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage:
            'radial-gradient(86% 138% at 50% 169%, #0A081C 0%, #0A081C 62%, #161144 75%, rgba(46, 31, 130, 0.88) 84%, rgba(133, 125, 255, 0.44) 89.5%, rgba(46, 31, 130, 0.28) 93.5%, rgba(20, 14, 61, 0.08) 97.5%, rgba(0, 0, 0, 0) 100%)',
          maskImage: 'radial-gradient(100% 96% at 50% 80%, #000 58%, transparent 100%)',
          WebkitMaskImage: 'radial-gradient(100% 96% at 50% 80%, #000 58%, transparent 100%)',
        }}
      />

      {/* Luminous periwinkle horizon crest */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage:
            'radial-gradient(82% 131% at 50% 169%, rgba(46, 31, 130, 0) 85.5%, rgba(46, 31, 130, 0.24) 90.5%, rgba(133, 125, 255, 0.34) 93.8%, rgba(46, 31, 130, 0.14) 97%, rgba(0, 0, 0, 0) 100%)',
        }}
      />

      {/* Midnight-navy planetary shadow core */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage:
            'radial-gradient(75% 120% at 50% 169%, rgba(5, 4, 14, 0.98) 0%, rgba(10, 8, 28, 0.95) 74%, rgba(10, 8, 28, 0.72) 92%, rgba(10, 8, 28, 0) 100%)',
        }}
      />
    </div>
  );
}

export default PlanetaryHorizonBg;
