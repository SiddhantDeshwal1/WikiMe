export const EASE_DRAWER = [0.22, 1, 0.36, 1] as const;
export const EASE_OUT = [0.2, 0, 0, 1] as const;

export const SPRING_LAYOUT = {
  type: 'spring',
  stiffness: 460,
  damping: 36,
  mass: 0.8,
} as const;

export const SPRING_PRESS = {
  type: 'spring',
  stiffness: 520,
  damping: 32,
  mass: 0.7,
} as const;
