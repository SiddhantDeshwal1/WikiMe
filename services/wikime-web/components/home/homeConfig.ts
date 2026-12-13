export type HomeSectionId = 'features' | 'how-it-works' | 'sources' | 'pricing';
export type BillingCycle = 'monthly' | 'yearly';

export interface HomeNavItem {
  id: HomeSectionId;
  label: string;
  href: `#${HomeSectionId}`;
}

export type OrbitPanelKind = 'card' | 'tile' | 'dark' | 'glass';
export type OrbitIconTint = 'lime' | 'lavender' | 'peach' | 'cobalt' | 'rose' | 'mint';

export interface OrbitPanelSpec {
  id: string;
  phiDeg: number;
  arcDeg: number;
  yOffsetPx: number;
  heightPx: number;
  kind: OrbitPanelKind;
  label?: string;
  supportingText?: string;
  iconTint?: OrbitIconTint;
  imageSrc?: string;
  imagePosition?: string;
  cardBackdropSrc?: string;
}

export interface WorkspacePreviewItem {
  id: string;
  title: string;
  caption: string;
  imageSrc: string;
  alt: string;
}

export interface WorkflowStepItem {
  id: string;
  step: string;
  title: string;
  description: string;
}

export interface PricingTierConfig {
  id: 'pro' | 'pro-plus' | 'business';
  name: string;
  monthlyCents: number;
  description: string;
  planNote: string;
  emphasized?: boolean;
}

export interface HomeFooterSectionLink {
  id: string;
  label: string;
  href: `#${HomeSectionId}`;
  sectionId: HomeSectionId;
}

export interface HomeFooterRouteLink {
  id: string;
  label: string;
  href: string;
  authHref?: string;
}

export type HomeFooterNavLink = HomeFooterSectionLink | HomeFooterRouteLink;

export const HOME_NAV_ITEMS: readonly HomeNavItem[] = [
  { id: 'features', label: 'Features', href: '#features' },
  { id: 'how-it-works', label: 'How it works', href: '#how-it-works' },
  { id: 'sources', label: 'Sources', href: '#sources' },
  { id: 'pricing', label: 'Pricing', href: '#pricing' },
] as const;

export const HERO_COPY = {
  titleLine1: 'Your second brain,',
  titleLine2: 'ready when you are.',
  subtitleLines: [
    'Save documents, notes, and transcripts in one place.',
    'Ask questions later, with sources you can verify.',
  ],
  primaryCta: 'Get started',
  secondaryCta: 'See how it works',
  leftCard: {
    titleLine1: 'Save now.',
    titleLine2: 'Find it later.',
    bodyLine1: 'Keep useful knowledge',
    bodyLine2: 'within reach.',
  },
  rightCard: {
    titleLine1: 'Every answer,',
    titleLine2: 'back to its source.',
    bodyLine1: 'Revisit the context',
    bodyLine2: 'behind your knowledge.',
  },
  badgeText: 'YOUR KNOWLEDGE • CONNECTED —',
  lowerLeftCaptionLines: ['Built for your documents,', 'notes, and transcripts.'],
  lowerRightCaptionLines: ['Less searching.', 'More remembering.'],
  figureImageSrc: '/images/home/orbit-figure.webp',
  figureImageAlt: 'Sculptural head silhouette surrounded by orbiting WikiMe knowledge cards',
  documentFormatSymbols: ['PDF', 'DOCX', 'MD', 'TXT'],
} as const;

export const ORBIT_RING_RADIUS_PX = 339;
export const ORBIT_RING_SECONDS = 46;

export const ORBIT_PANELS: readonly OrbitPanelSpec[] = [
  {
    id: 'documents',
    phiDeg: -18.1,
    arcDeg: 33.5,
    yOffsetPx: -34.3,
    heightPx: 84.2,
    kind: 'card',
    label: 'Documents',
    supportingText: 'Keep useful files together.',
    iconTint: 'lime',
    cardBackdropSrc: '/images/home/tile-citation.webp',
  },
  {
    id: 'notes',
    phiDeg: -4.9,
    arcDeg: 29.2,
    yOffsetPx: 102,
    heightPx: 74.5,
    kind: 'card',
    label: 'Notes',
    supportingText: 'Capture what matters.',
    iconTint: 'lavender',
  },
  {
    id: 'transcripts',
    phiDeg: 47.3,
    arcDeg: 38.9,
    yOffsetPx: 43.6,
    heightPx: 74.1,
    kind: 'card',
    label: 'Transcripts',
    supportingText: 'Revisit the details.',
    iconTint: 'peach',
  },
  {
    id: 'tile-doc-1',
    phiDeg: -41.5,
    arcDeg: 29.6,
    yOffsetPx: 86.4,
    heightPx: 89.7,
    kind: 'tile',
    imageSrc: '/images/home/tile-document.webp',
    imagePosition: '50% 40%',
  },
  {
    id: 'tile-summary-1',
    phiDeg: 44.3,
    arcDeg: 29,
    yOffsetPx: 157.6,
    heightPx: 75.6,
    kind: 'tile',
    imageSrc: '/images/home/tile-summary.webp',
    imagePosition: '50% 50%',
  },
  {
    id: 'summaries',
    phiDeg: -103.8,
    arcDeg: 24,
    yOffsetPx: -30,
    heightPx: 92,
    kind: 'card',
    label: 'Summaries',
    supportingText: 'Review before saving.',
    iconTint: 'cobalt',
  },
  {
    id: 'dark-accent',
    phiDeg: 112.6,
    arcDeg: 20.8,
    yOffsetPx: -22,
    heightPx: 90,
    kind: 'dark',
  },
  {
    id: 'tile-citation-1',
    phiDeg: -105.2,
    arcDeg: 21,
    yOffsetPx: 90.9,
    heightPx: 73,
    kind: 'tile',
    imageSrc: '/images/home/tile-citation.webp',
    imagePosition: '50% 45%',
  },
  {
    id: 'glass-1',
    phiDeg: -127.3,
    arcDeg: 16,
    yOffsetPx: 72.5,
    heightPx: 78,
    kind: 'glass',
  },
  {
    id: 'sources',
    phiDeg: 115.5,
    arcDeg: 25,
    yOffsetPx: 120,
    heightPx: 70,
    kind: 'card',
    label: 'Sources',
    supportingText: 'Follow every citation.',
    iconTint: 'rose',
  },
  {
    id: 'recall',
    phiDeg: 150,
    arcDeg: 22,
    yOffsetPx: -30,
    heightPx: 92,
    kind: 'card',
    label: 'Recall',
    supportingText: 'Ask in your own words.',
    iconTint: 'mint',
  },
  {
    id: 'tile-doc-2',
    phiDeg: 178,
    arcDeg: 26,
    yOffsetPx: 70,
    heightPx: 84,
    kind: 'tile',
    imageSrc: '/images/home/tile-document.webp',
    imagePosition: '50% 40%',
  },
  {
    id: 'glass-2',
    phiDeg: -150,
    arcDeg: 22,
    yOffsetPx: -25,
    heightPx: 100,
    kind: 'glass',
  },
  {
    id: 'glass-3',
    phiDeg: -175,
    arcDeg: 18,
    yOffsetPx: 150,
    heightPx: 50,
    kind: 'glass',
  },
] as const;

export const UNIQUE_WORKSPACE_PREVIEWS: readonly WorkspacePreviewItem[] = [
  {
    id: 'document-upload',
    title: 'Document upload',
    caption: 'Capture .pdf, .docx, .md, and .txt files into your queue.',
    imageSrc: '/images/home/preview-upload.webp',
    alt: 'Illustrative WikiMe document upload queue preview',
  },
  {
    id: 'summary-review',
    title: 'Summary review',
    caption: 'Edit titles and extracted summaries before indexing.',
    imageSrc: '/images/home/preview-summary.webp',
    alt: 'Illustrative WikiMe summary review editor preview',
  },
  {
    id: 'knowledge-library',
    title: 'Knowledge library',
    caption: 'Browse and filter saved documents, notes, and transcripts.',
    imageSrc: '/images/home/preview-library.webp',
    alt: 'Illustrative WikiMe searchable knowledge library preview',
  },
  {
    id: 'answer-citations',
    title: 'Answer with citations',
    caption: 'Follow source excerpts and page numbers behind each answer.',
    imageSrc: '/images/home/preview-citations.webp',
    alt: 'Illustrative WikiMe chat answer with verified citations preview',
  },
  {
    id: 'overlap-conflict-review',
    title: 'Overlap and conflict review',
    caption: 'Reconcile duplicate or overlapping claims side by side.',
    imageSrc: '/images/home/preview-conflicts.webp',
    alt: 'Illustrative WikiMe overlap and conflict review preview',
  },
] as const;

/** Ten orbital slots formed by repeating the 5 local WikiMe workspace previews. */
export const ORBITAL_GALLERY_PREVIEWS: readonly WorkspacePreviewItem[] = [
  ...UNIQUE_WORKSPACE_PREVIEWS,
  ...UNIQUE_WORKSPACE_PREVIEWS,
];

export const GALLERY_COPY = {
  eyebrow: 'Your personal knowledge workspace',
  titleLine1: 'Everything you save.',
  titleLine2: 'Ready to answer.',
  subtitle:
    'Bring your documents, notes, and transcripts together. Review what gets saved, then ask WikiMe questions and follow the sources behind each answer.',
  primaryCta: 'Start your knowledge library',
  secondaryCta: 'Explore the workflow',
  previewDisclosure: 'Illustrative workspace previews.',
} as const;

export const WORKFLOW_STRIP_STEPS: readonly WorkflowStepItem[] = [
  {
    id: 'capture',
    step: '01',
    title: 'Capture',
    description: 'Upload PDF, DOCX, Markdown, or text files, or paste a note.',
  },
  {
    id: 'review',
    step: '02',
    title: 'Review',
    description: 'Check summaries and resolve overlapping information before saving.',
  },
  {
    id: 'recall',
    step: '03',
    title: 'Recall',
    description: 'Ask questions and revisit the sources behind the answer.',
  },
] as const;

export const PRICING_STATUS = 'ILLUSTRATIVE' as const;
export const ANNUAL_DISCOUNT_PERCENT = 20;

export const PRICING_COPY = {
  eyebrow: 'Plans & pricing',
  titleLine1: 'Choose room for',
  titleLine2: 'your next idea.',
  subtitle: 'Explore a plan for your personal knowledge library or business.',
  disclosure: 'Illustrative pricing. Plans, limits, and billing are not yet available.',
  yearlySavingsBadge: `Save ${ANNUAL_DISCOUNT_PERCENT}%`,
  capabilitiesHeading: 'WikiMe capabilities',
  cardButtonLabel: 'Subscriptions coming soon',
  bottomCtaLabel: 'Get started with WikiMe',
} as const;

export const WIKIME_CAPABILITIES_LIST: readonly string[] = [
  'Document and note capture.',
  'Summary review before saving.',
  'Knowledge library and search.',
  'Questions answered with source citations.',
  'Overlap and conflict review.',
] as const;

export const PRICING_TIERS: readonly PricingTierConfig[] = [
  {
    id: 'pro',
    name: 'Pro',
    monthlyCents: 2000,
    description: 'For your personal knowledge library.',
    planNote: 'Usage limits to be finalized.',
  },
  {
    id: 'pro-plus',
    name: 'Pro Plus',
    monthlyCents: 10000,
    description: 'For a growing collection of documents and research.',
    planNote: 'Additional allowances to be finalized.',
    emphasized: true,
  },
  {
    id: 'business',
    name: 'Business',
    monthlyCents: 100000,
    description: 'For business knowledge and reference material.',
    planNote: 'Business features and terms to be finalized.',
  },
] as const;

export const HOME_FOOTER_CONFIG = {
  brandName: 'wikime',
  tagline: 'Your personal second brain, built to answer.',
  col1Title: 'NAVIGATION',
  col1Links: [
    { id: 'features', label: 'Features', href: '#features', sectionId: 'features' },
    { id: 'how-it-works', label: 'How it works', href: '#how-it-works', sectionId: 'how-it-works' },
    { id: 'sources', label: 'Sources', href: '#sources', sectionId: 'sources' },
    { id: 'pricing', label: 'Pricing', href: '#pricing', sectionId: 'pricing' },
    { id: 'try-wikime', label: 'Try WikiMe', href: '/login', authHref: '/chat' },
  ] satisfies readonly HomeFooterNavLink[],
  col2Title: 'WORKSPACE',
  col2Links: [
    { id: 'open-chat', label: 'Open Chat', href: '/chat' },
    { id: 'create-account', label: 'Create Account', href: '/signup' },
    { id: 'sign-in', label: 'Sign In', href: '/login' },
  ] satisfies readonly HomeFooterRouteLink[],
  accentLight: '#5B9BFF',
  accentMid: '#2563EB',
  accentDark: '#0B226B',
} as const;

const USD_CURRENCY_FORMATTER = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  maximumFractionDigits: 0,
});

export function formatUsdFromCents(cents: number): string {
  return USD_CURRENCY_FORMATTER.format(Math.round(cents / 100));
}

export function getDisplayMonthlyCents(
  monthlyCents: number,
  billingCycle: BillingCycle,
  discountPercent: number = ANNUAL_DISCOUNT_PERCENT,
): number {
  if (billingCycle === 'monthly') {
    return monthlyCents;
  }
  return Math.round((monthlyCents * (100 - discountPercent)) / 100);
}

export function getAnnualChargeCents(
  monthlyCents: number,
  discountPercent: number = ANNUAL_DISCOUNT_PERCENT,
): number {
  return getDisplayMonthlyCents(monthlyCents, 'yearly', discountPercent) * 12;
}

let activeCancelHomeScroll: (() => void) | null = null;

function easeInOutCubic(progress: number): number {
  return progress < 0.5
    ? 4 * progress * progress * progress
    : 1 - Math.pow(-2 * progress + 2, 3) / 2;
}

function getSectionScrollOffset(target: HTMLElement): number {
  const header = document.querySelector('header');
  const headerPosition = header ? window.getComputedStyle(header).position : '';
  const isPinnedHeader = headerPosition === 'sticky' || headerPosition === 'fixed';
  if (!isPinnedHeader) {
    return 0;
  }

  const scrollMargin = Number.parseFloat(window.getComputedStyle(target).scrollMarginTop);
  if (Number.isFinite(scrollMargin) && scrollMargin > 0) {
    return scrollMargin;
  }

  if (header) {
    const height = header.getBoundingClientRect().height;
    if (Number.isFinite(height) && height > 0) {
      return height;
    }
  }
  return 72;
}

/**
 * Smoothly scrolls to a homepage section using requestAnimationFrame easing,
 * honoring prefers-reduced-motion, sticky header/scroll-margin-top offsets,
 * URL hash updates, and cancellation on manual user scroll or unmount.
 */
export function scrollToHomeSection(
  id: HomeSectionId,
  onSelect?: (section: HomeSectionId) => void,
  onSettled?: () => void,
): () => void {
  if (activeCancelHomeScroll) {
    activeCancelHomeScroll();
    activeCancelHomeScroll = null;
  }

  onSelect?.(id);

  if (typeof window === 'undefined' || typeof document === 'undefined') {
    onSettled?.();
    return () => {};
  }

  if (typeof window.history?.replaceState === 'function') {
    window.history.replaceState(null, '', `#${id}`);
  }

  const target = document.getElementById(id);
  if (!target) {
    onSettled?.();
    return () => {};
  }

  const offset = getSectionScrollOffset(target);
  const startY = window.scrollY;
  const maxScrollY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
  const rawTargetY = startY + target.getBoundingClientRect().top - offset;
  const targetY = Math.min(maxScrollY, Math.max(0, rawTargetY));
  const distance = targetY - startY;

  const prefersReducedMotion =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (
    prefersReducedMotion ||
    typeof window.requestAnimationFrame !== 'function' ||
    Math.abs(distance) < 1
  ) {
    window.scrollTo(0, targetY);
    onSettled?.();
    return () => {};
  }

  const durationMs = Math.min(720, Math.max(380, Math.abs(distance) * 0.35));
  let rafId = 0;
  let startTime: number | null = null;
  let cancelled = false;

  const handleUserScroll = () => {
    cancel();
  };

  const cancel = () => {
    if (cancelled) return;
    cancelled = true;
    if (rafId !== 0) {
      window.cancelAnimationFrame(rafId);
      rafId = 0;
    }
    window.removeEventListener('wheel', handleUserScroll);
    window.removeEventListener('touchstart', handleUserScroll);
    if (activeCancelHomeScroll === cancel) {
      activeCancelHomeScroll = null;
    }
    onSettled?.();
  };

  activeCancelHomeScroll = cancel;
  window.addEventListener('wheel', handleUserScroll, { passive: true });
  window.addEventListener('touchstart', handleUserScroll, { passive: true });

  const step = (now: number) => {
    if (cancelled) return;
    if (startTime === null) {
      startTime = now;
    }
    const elapsed = now - startTime;
    const progress = Math.min(1, elapsed / durationMs);
    const eased = easeInOutCubic(progress);
    window.scrollTo(0, startY + distance * eased);

    if (progress < 1) {
      rafId = window.requestAnimationFrame(step);
    } else {
      cancel();
    }
  };

  rafId = window.requestAnimationFrame(step);
  return cancel;
}
