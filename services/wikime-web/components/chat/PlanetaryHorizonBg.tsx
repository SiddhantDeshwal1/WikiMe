import { cn } from '@/lib/utils';

export function PlanetaryHorizonBg({
  className,
  paused = false,
}: {
  className?: string;
  paused?: boolean;
}) {
  return (
    <div
      aria-hidden="true"
      data-planetary-paused={paused ? 'true' : 'false'}
      className={cn(
        'pointer-events-none select-none absolute inset-0 overflow-hidden bg-[#030308]',
        paused && 'wm-planetary-paused',
        className,
      )}
    >
      <svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" className="h-full w-full">
        <defs>
          <filter id="wm-planetary-blur" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="44" />
          </filter>
          <filter id="wm-planetary-crest-blur" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="20" />
          </filter>
          <radialGradient
            id="wm-planetary-halo"
            cx="720"
            cy="1525"
            r="1240"
            gradientUnits="userSpaceOnUse"
          >
            <stop offset="0%" stopColor="#0A081C" stopOpacity="1" />
            <stop offset="64%" stopColor="#0A081C" stopOpacity="1" />
            <stop offset="77%" stopColor="#161144" stopOpacity="0.96" />
            <stop offset="84.5%" stopColor="#2E1F82" stopOpacity="0.88" />
            <stop offset="89.5%" stopColor="#857DFF" stopOpacity="0.46" />
            <stop offset="93.5%" stopColor="#2E1F82" stopOpacity="0.34" />
            <stop offset="97.5%" stopColor="#140E3D" stopOpacity="0.1" />
            <stop offset="100%" stopColor="#030308" stopOpacity="0" />
          </radialGradient>
          <radialGradient
            id="wm-planetary-crest"
            cx="720"
            cy="1525"
            r="1180"
            gradientUnits="userSpaceOnUse"
          >
            <stop offset="87%" stopColor="#2E1F82" stopOpacity="0" />
            <stop offset="91.5%" stopColor="#2E1F82" stopOpacity="0.24" />
            <stop offset="94.2%" stopColor="#857DFF" stopOpacity="0.34" />
            <stop offset="96.8%" stopColor="#2E1F82" stopOpacity="0.16" />
            <stop offset="100%" stopColor="#030308" stopOpacity="0" />
          </radialGradient>
          <radialGradient
            id="wm-planetary-core"
            cx="720"
            cy="1525"
            r="1080"
            gradientUnits="userSpaceOnUse"
          >
            <stop offset="0%" stopColor="#05040E" stopOpacity="0.96" />
            <stop offset="74%" stopColor="#0A081C" stopOpacity="0.94" />
            <stop offset="92%" stopColor="#0A081C" stopOpacity="0.72" />
            <stop offset="100%" stopColor="#0A081C" stopOpacity="0" />
          </radialGradient>
        </defs>

        <rect width="1440" height="900" fill="#030308" />
        <g className="wm-planetary-drift">
          <circle
            cx="720"
            cy="1525"
            r="1240"
            fill="url(#wm-planetary-halo)"
            filter="url(#wm-planetary-blur)"
          />
        </g>
        <g className="wm-planetary-crest">
          <circle
            cx="720"
            cy="1525"
            r="1180"
            fill="url(#wm-planetary-crest)"
            filter="url(#wm-planetary-crest-blur)"
          />
        </g>
        <circle cx="720" cy="1525" r="1080" fill="url(#wm-planetary-core)" />
      </svg>
    </div>
  );
}

export default PlanetaryHorizonBg;
