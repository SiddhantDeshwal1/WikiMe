export const motionTokens = {
  ease: {
    enter: [0.22, 1, 0.36, 1] as const,
    standard: [0.2, 0, 0, 1] as const,
  },
  duration: {
    fast: 0.15,
  },
  spring: {
    snappy: { type: 'spring' as const, stiffness: 520, damping: 36, mass: 0.8 },
    morph: { type: 'spring' as const, stiffness: 420, damping: 34, mass: 0.85 },
  },
  blur: {
    soft: 4,
    subtle: 2,
  },
} as const;
