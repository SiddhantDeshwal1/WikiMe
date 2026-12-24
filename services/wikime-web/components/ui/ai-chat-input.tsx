'use client';

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import Image from 'next/image';
import * as Tooltip from '@radix-ui/react-tooltip';
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  FileText,
  Paperclip,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { transcribeAudio } from '@/lib/apiClient';
import {
  formatMicrophoneError,
  pickSupportedAudioMimeType,
  stopMediaRecorderToBlob,
} from '@/lib/audio/recorder';
import { blobTo16kMonoWav, MAX_VOICE_RECORDING_SECONDS } from '@/lib/audio/wavEncoder';
import { validateIngestFilesPartial } from '@/lib/commands';
import { INGEST_LIMITS, MODEL_PROFILES } from '@/lib/constants';
import type {
  ChatModelCapabilityDTO,
  EffortLevel as ApiEffortLevel,
  ModelProfileId,
} from '@/lib/dtos';
import { cn } from '@/lib/utils';

export type ModelName = (typeof MODEL_PROFILES)[keyof typeof MODEL_PROFILES]['label'];

export type EffortLevel = 'Low' | 'Medium' | 'High';

export interface PromptAttachment {
  id: string;
  file: File;
  previewUrl: string;
  width?: number;
  height?: number;
  kind?: 'image' | 'document';
}

export interface PromptSubmitData {
  text: string;
  model: ModelName;
  modelProfile: ModelProfileId;
  effort: EffortLevel;
  effortValue: ApiEffortLevel;
  attachments: File[];
}

export interface PromptInputProps extends Omit<
  React.HTMLAttributes<HTMLDivElement>,
  'onSubmit' | 'onChange'
> {
  value?: string;
  defaultValue?: string;
  onChange?: (value: string) => void;
  onSubmit?: (data: PromptSubmitData) => boolean | void | Promise<boolean | void>;
  placeholder?: string;
  disabled?: boolean;
  autoFocus?: boolean;
  maxAttachments?: number;
  model?: ModelName;
  defaultModel?: ModelName;
  onModelChange?: (model: ModelName) => void;
  availableModels?: ChatModelCapabilityDTO[];
  effort?: EffortLevel;
  defaultEffort?: EffortLevel;
  onEffortChange?: (effort: EffortLevel) => void;
  supportedEfforts?: ApiEffortLevel[];
  onAttachmentsChange?: (files: File[]) => void;
  isStreaming?: boolean;
  onStopGeneration?: () => void;
  isVoiceActive?: boolean;
  onVoiceToggle?: () => void;
  voiceOverlay?: React.ReactNode;
}

export interface DocumentAttachmentTileProps {
  file: File;
  onRemove?: () => void;
  index?: number;
  interactive?: boolean;
  className?: string;
}

interface FrameRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

type GalleryPhase = 'opening' | 'open' | 'closing';

const SPRING_EASE = 'cubic-bezier(0.175, 0.885, 0.32, 1.275)';

const MODELS: readonly ModelName[] = [
  MODEL_PROFILES.everyday.label,
  MODEL_PROFILES.reasoning.label,
];

const EFFORT_LEVELS: readonly EffortLevel[] = ['Low', 'Medium', 'High'];

export function modelLabelToProfileId(model: ModelName): ModelProfileId {
  return model === MODEL_PROFILES.reasoning.label ? 'reasoning' : 'everyday';
}

export function profileIdToModelLabel(profile: ModelProfileId): ModelName {
  return profile === 'reasoning' ? MODEL_PROFILES.reasoning.label : MODEL_PROFILES.everyday.label;
}

export function effortLabelToApiValue(effort: EffortLevel): ApiEffortLevel {
  if (effort === 'High') return 'high';
  if (effort === 'Medium') return 'medium';
  return 'low';
}

export function apiValueToEffortLabel(effort: ApiEffortLevel): EffortLevel {
  if (effort === 'high') return 'High';
  if (effort === 'medium') return 'Medium';
  return 'Low';
}

function getPrefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => getPrefersReducedMotion());

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return undefined;
    }
    const mediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    setReduced(mediaQuery.matches);

    const handleChange = (event: MediaQueryListEvent) => {
      setReduced(event.matches);
    };
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);

  return reduced;
}

function createAttachmentId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `att-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

function getFileExtension(filename: string): string {
  const base = filename.trim().split(/[\\/]/).pop() ?? filename.trim();
  const lower = base.toLowerCase();
  if (lower === 'dockerfile') return 'DOCKERFILE';
  if (lower === 'makefile') return 'MAKEFILE';
  const dotIndex = base.lastIndexOf('.');
  if (dotIndex <= 0 || dotIndex === base.length - 1) {
    return 'FILE';
  }
  return base.slice(dotIndex + 1, dotIndex + 11).toUpperCase();
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    const kb = bytes / 1024;
    return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function getDragFileCount(dataTransfer: DataTransfer | null | undefined): number {
  if (!dataTransfer) return 0;
  if (dataTransfer.items && dataTransfer.items.length > 0) {
    const fileItems = Array.from(dataTransfer.items).filter((item) => item.kind === 'file');
    if (fileItems.length > 0) return fileItems.length;
  }
  if (dataTransfer.files && dataTransfer.files.length > 0) {
    return dataTransfer.files.length;
  }
  if (dataTransfer.types && Array.from(dataTransfer.types).includes('Files')) {
    return 1;
  }
  return 0;
}

function toFrameRect(rect: DOMRect): FrameRect {
  return {
    left: rect.left,
    top: rect.top,
    width: rect.width,
    height: rect.height,
  };
}

function isRectInViewport(rect: DOMRect | null | undefined): rect is DOMRect {
  if (!rect || typeof window === 'undefined') return false;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  return (
    rect.width > 0 &&
    rect.height > 0 &&
    rect.right > 0 &&
    rect.left < vw &&
    rect.bottom > 0 &&
    rect.top < vh
  );
}

function computeTargetRect(
  naturalW: number,
  naturalH: number,
  viewportW: number,
  viewportH: number,
): FrameRect {
  const safeW = naturalW > 0 ? naturalW : 800;
  const safeH = naturalH > 0 ? naturalH : 600;
  const maxW = Math.min(viewportW * 0.86, 560);
  const maxH = Math.min(viewportH * 0.78, 720);
  const scale = Math.min(maxW / safeW, maxH / safeH, 1.6);
  const width = Math.max(1, Math.round(safeW * scale));
  const height = Math.max(1, Math.round(safeH * scale));
  return {
    left: Math.round((viewportW - width) / 2),
    top: Math.round((viewportH - height) / 2),
    width,
    height,
  };
}

function ArrowUpIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" className={cn('h-4 w-4', className)} aria-hidden="true">
      <path
        d="M8 13V3.25M8 3.25L3.75 7.5M8 3.25L12.25 7.5"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function MicIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" className={cn('h-4 w-4', className)} aria-hidden="true">
      <rect
        x="5.75"
        y="2.25"
        width="4.5"
        height="7"
        rx="2.25"
        stroke="currentColor"
        strokeWidth="1.4"
      />
      <path
        d="M3.5 7.5C3.5 9.98528 5.51472 12 8 12C10.4853 12 12.5 9.98528 12.5 7.5M8 12V14.25"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

function StopIcon({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 16 16"
      fill="currentColor"
      className={cn('h-3.5 w-3.5', className)}
      aria-hidden="true"
    >
      <rect x="3.5" y="3.5" width="9" height="9" rx="2" />
    </svg>
  );
}

function DynamicBarsIcon({
  effort,
  prefersReducedMotion,
  className,
}: {
  effort: EffortLevel;
  prefersReducedMotion: boolean;
  className?: string;
}) {
  const activeCount = effort === 'Low' ? 1 : effort === 'Medium' ? 2 : 3;
  const bars = [
    { x: 2, y: 8.5, height: 5.5, active: activeCount >= 1 },
    { x: 6.5, y: 5.5, height: 8.5, active: activeCount >= 2 },
    { x: 11, y: 2.5, height: 11.5, active: activeCount >= 3 },
  ];

  return (
    <svg
      viewBox="0 0 15 16"
      fill="currentColor"
      className={cn('h-3.5 w-3.5 shrink-0', className)}
      aria-hidden="true"
    >
      {bars.map((bar, index) => (
        <rect
          key={index}
          x={bar.x}
          y={bar.y}
          width="2.25"
          height={bar.height}
          rx="1.125"
          style={{
            opacity: bar.active ? 1 : 0.25,
            transition: prefersReducedMotion
              ? 'none'
              : `opacity 240ms ${SPRING_EASE}, transform 240ms ${SPRING_EASE}`,
            transformOrigin: `${bar.x + 1.125}px 14px`,
            transform: bar.active ? 'scaleY(1)' : 'scaleY(0.82)',
          }}
        />
      ))}
    </svg>
  );
}

function ModelIcon({ className }: { className?: string }) {
  return (
    <Image
      src="/brands/nvidia.svg"
      alt=""
      width={16}
      height={16}
      className={cn('h-4 w-4 shrink-0', className)}
      aria-hidden="true"
    />
  );
}

function MorphingText({
  text,
  prefersReducedMotion,
  className,
}: {
  text: string;
  prefersReducedMotion: boolean;
  className?: string;
}) {
  const measureRef = useRef<HTMLSpanElement | null>(null);
  const [measuredWidth, setMeasuredWidth] = useState<number | null>(null);
  const [entering, setEntering] = useState(false);
  const previousTextRef = useRef(text);

  useLayoutEffect(() => {
    const el = measureRef.current;
    if (el) {
      const nextWidth = Math.ceil(el.getBoundingClientRect().width);
      setMeasuredWidth(nextWidth > 0 ? nextWidth : null);
    }

    if (previousTextRef.current !== text) {
      previousTextRef.current = text;
      if (prefersReducedMotion) {
        setEntering(false);
        return undefined;
      }
      setEntering(true);
      const raf = window.requestAnimationFrame(() => {
        setEntering(false);
      });
      return () => window.cancelAnimationFrame(raf);
    }
    return undefined;
  }, [prefersReducedMotion, text]);

  return (
    <span
      className={cn('relative inline-flex items-center overflow-hidden align-middle', className)}
      style={{
        width: measuredWidth !== null ? `${measuredWidth}px` : 'auto',
        transition: prefersReducedMotion ? 'none' : `width 280ms ${SPRING_EASE}`,
      }}
    >
      <span
        ref={measureRef}
        aria-hidden="true"
        className="pointer-events-none invisible absolute left-0 top-0 whitespace-nowrap"
      >
        {text}
      </span>
      <span
        className="inline-block whitespace-nowrap"
        style={{
          opacity: entering ? 0.35 : 1,
          transform: entering ? 'scale(0.88) translateY(2px)' : 'scale(1) translateY(0)',
          transition: prefersReducedMotion
            ? 'none'
            : `opacity 240ms ease, transform 300ms ${SPRING_EASE}`,
        }}
      >
        {text}
      </span>
    </span>
  );
}

export function DocumentAttachmentTile({
  file,
  onRemove,
  index = 0,
  interactive = true,
  className,
}: DocumentAttachmentTileProps) {
  const extension = getFileExtension(file.name);
  const formattedSize = formatFileSize(file.size);

  return (
    <div
      style={{ animationDelay: `${index * 35}ms` }}
      className={cn(
        'group relative flex h-24 w-48 shrink-0 flex-col justify-between overflow-hidden rounded-[12px] border border-border bg-[#141414] p-2.5 text-[#f4f4f4] animate-in fade-in slide-in-from-top-3 zoom-in-90 duration-400 motion-reduce:animate-none',
        className,
      )}
    >
      <div className="flex items-center justify-between gap-2 pr-6">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-border bg-[#1c1c1e] text-[#f4f4f4]/80">
          <FileText className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
        </span>
        <span className="rounded-md bg-[#f4f4f4]/8 px-1.5 py-0.5 font-sans text-[10px] font-medium uppercase tracking-wide text-[#f4f4f4]/70">
          {extension}
        </span>
      </div>

      <div className="min-w-0">
        <p className="truncate text-xs font-medium text-[#f4f4f4]" title={file.name}>
          {file.name}
        </p>
        <span className="text-[11px] text-[#f4f4f4]/55">{formattedSize}</span>
      </div>

      {onRemove ? (
        <button
          type="button"
          tabIndex={interactive ? 0 : -1}
          onClick={(event) => {
            event.stopPropagation();
            onRemove();
          }}
          aria-label={`Remove ${file.name}`}
          className="absolute right-1 top-1 flex min-h-6 min-w-6 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/20 bg-[#0b0b0b]/85 text-[#f4f4f4] opacity-0 shadow-sm backdrop-blur-sm transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40 [@media(pointer:coarse)]:min-h-8 [@media(pointer:coarse)]:min-w-8 [@media(pointer:coarse)]:opacity-100"
        >
          <X className="h-3 w-3" strokeWidth={2} aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}

function AttachmentThumb({
  attachment,
  index,
  interactive,
  buttonRef,
  onRemove,
  onOpen,
}: {
  attachment: PromptAttachment;
  index: number;
  interactive: boolean;
  buttonRef: (node: HTMLButtonElement | null) => void;
  onRemove: () => void;
  onOpen: (id: string) => void;
}) {
  return (
    <div
      style={{ animationDelay: `${index * 35}ms` }}
      className="group relative h-24 w-24 shrink-0 overflow-hidden rounded-[12px] border border-border bg-[#141414] animate-in fade-in slide-in-from-top-3 zoom-in-90 duration-400 motion-reduce:animate-none"
    >
      <button
        ref={buttonRef}
        type="button"
        tabIndex={interactive ? 0 : -1}
        onClick={() => onOpen(attachment.id)}
        aria-label={`Preview ${attachment.file.name}`}
        className="h-full w-full cursor-zoom-in overflow-hidden rounded-[12px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- blob URLs for local image previews are rendered directly */}
        <img
          src={attachment.previewUrl}
          alt={attachment.file.name}
          className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-105 motion-reduce:transition-none"
        />
      </button>
      <button
        type="button"
        tabIndex={interactive ? 0 : -1}
        onClick={(event) => {
          event.stopPropagation();
          onRemove();
        }}
        aria-label={`Remove ${attachment.file.name}`}
        className="absolute right-1 top-1 flex min-h-6 min-w-6 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/20 bg-[#0b0b0b]/85 text-[#f4f4f4] opacity-0 shadow-sm backdrop-blur-sm transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40 [@media(pointer:coarse)]:min-h-8 [@media(pointer:coarse)]:min-w-8 [@media(pointer:coarse)]:opacity-100"
      >
        <X className="h-3 w-3" strokeWidth={2} aria-hidden="true" />
      </button>
    </div>
  );
}

function AttachmentGalleryModal({
  attachments,
  initialActiveId,
  thumbRefs,
  prefersReducedMotion,
  onCloseComplete,
}: {
  attachments: PromptAttachment[];
  initialActiveId: string;
  thumbRefs: React.RefObject<Map<string, HTMLButtonElement | null>>;
  prefersReducedMotion: boolean;
  onCloseComplete: () => void;
}) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const closeTimerRef = useRef<number | null>(null);
  const hasCompletedCloseRef = useRef(false);

  const [activeId, setActiveId] = useState<string>(initialActiveId);
  const [phase, setPhase] = useState<GalleryPhase>('opening');
  const [originRect] = useState<FrameRect | null>(() => {
    const rect = thumbRefs.current.get(initialActiveId)?.getBoundingClientRect();
    return isRectInViewport(rect) ? toFrameRect(rect) : null;
  });
  const [closeRect, setCloseRect] = useState<FrameRect | null>(null);
  const [viewport, setViewport] = useState<{ width: number; height: number }>(() => ({
    width: typeof window !== 'undefined' ? window.innerWidth : 1280,
    height: typeof window !== 'undefined' ? window.innerHeight : 720,
  }));

  const activeIndex = useMemo(() => {
    const idx = attachments.findIndex((item) => item.id === activeId);
    return idx >= 0 ? idx : 0;
  }, [activeId, attachments]);

  const currentAttachment = attachments[activeIndex];

  const targetRect = useMemo(() => {
    if (!currentAttachment) {
      return computeTargetRect(800, 600, viewport.width, viewport.height);
    }
    return computeTargetRect(
      currentAttachment.width ?? 800,
      currentAttachment.height ?? 600,
      viewport.width,
      viewport.height,
    );
  }, [currentAttachment, viewport.height, viewport.width]);

  const finalizeClose = useCallback(() => {
    if (hasCompletedCloseRef.current) return;
    hasCompletedCloseRef.current = true;
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    const thumbBtn = thumbRefs.current.get(activeId);
    if (thumbBtn && thumbBtn.isConnected) {
      thumbBtn.focus({ preventScroll: true });
    }
    onCloseComplete();
  }, [activeId, onCloseComplete, thumbRefs]);

  const triggerClose = useCallback(() => {
    if (phase === 'closing') return;
    if (prefersReducedMotion) {
      setCloseRect(null);
      setPhase('closing');
      return;
    }
    const liveRect = thumbRefs.current.get(activeId)?.getBoundingClientRect();
    setCloseRect(isRectInViewport(liveRect) ? toFrameRect(liveRect) : null);
    setPhase('closing');
  }, [activeId, phase, prefersReducedMotion, thumbRefs]);

  const goPrev = useCallback(() => {
    if (attachments.length <= 1 || phase === 'closing') return;
    const prevIdx = (activeIndex - 1 + attachments.length) % attachments.length;
    const prevItem = attachments[prevIdx];
    if (prevItem) {
      setActiveId(prevItem.id);
    }
  }, [activeIndex, attachments, phase]);

  const goNext = useCallback(() => {
    if (attachments.length <= 1 || phase === 'closing') return;
    const nextIdx = (activeIndex + 1) % attachments.length;
    const nextItem = attachments[nextIdx];
    if (nextItem) {
      setActiveId(nextItem.id);
    }
  }, [activeIndex, attachments, phase]);

  // Lock body scroll and clean up close timer on unmount
  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = prevOverflow;
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
    };
  }, []);

  // Opening phase: paint originRect first, then transition to open on next frame
  useEffect(() => {
    if (phase !== 'opening') return undefined;
    const raf = window.requestAnimationFrame(() => {
      setPhase('open');
    });
    return () => window.cancelAnimationFrame(raf);
  }, [phase]);

  // Closing fallback timer if onTransitionEnd does not fire
  useEffect(() => {
    if (phase !== 'closing') return undefined;
    const delay = prefersReducedMotion ? 140 : 340;
    closeTimerRef.current = window.setTimeout(finalizeClose, delay);
    return () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
    };
  }, [finalizeClose, phase, prefersReducedMotion]);

  // Focus close button on mount
  useEffect(() => {
    closeButtonRef.current?.focus({ preventScroll: true });
  }, []);

  // Keep targetRect responsive on window resize
  useEffect(() => {
    const handleResize = () => {
      setViewport({
        width: window.innerWidth,
        height: window.innerHeight,
      });
    };
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  // Keyboard navigation & focus trap
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (phase === 'closing') return;

      if (event.key === 'Escape') {
        event.preventDefault();
        triggerClose();
        return;
      }

      if (event.key === 'ArrowLeft' && attachments.length > 1) {
        event.preventDefault();
        goPrev();
        return;
      }

      if (event.key === 'ArrowRight' && attachments.length > 1) {
        event.preventDefault();
        goNext();
        return;
      }

      if (event.key === 'Tab') {
        const dialogEl = dialogRef.current;
        if (!dialogEl) return;
        const focusables = Array.from(
          dialogEl.querySelectorAll<HTMLElement>(
            'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        ).filter((el) => el.getAttribute('aria-hidden') !== 'true');

        if (focusables.length === 0) {
          event.preventDefault();
          return;
        }

        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const activeEl = document.activeElement as HTMLElement | null;

        if (!dialogEl.contains(activeEl)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
          return;
        }

        if (event.shiftKey && activeEl === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && activeEl === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [attachments.length, goNext, goPrev, phase, triggerClose]);

  if (!currentAttachment || typeof document === 'undefined') {
    return null;
  }

  let frameStyle: React.CSSProperties;
  if (prefersReducedMotion) {
    frameStyle = {
      left: targetRect.left,
      top: targetRect.top,
      width: targetRect.width,
      height: targetRect.height,
      borderRadius: 20,
      opacity: phase === 'open' ? 1 : 0,
      transform: 'scale(1)',
      transition: 'opacity 120ms ease-out',
    };
  } else if (phase === 'opening') {
    frameStyle = originRect
      ? {
          left: originRect.left,
          top: originRect.top,
          width: originRect.width,
          height: originRect.height,
          borderRadius: 12,
          opacity: 1,
          transform: 'scale(1)',
          transition: 'none',
        }
      : {
          left: targetRect.left,
          top: targetRect.top,
          width: targetRect.width,
          height: targetRect.height,
          borderRadius: 20,
          opacity: 0,
          transform: 'scale(0.94)',
          transition: 'none',
        };
  } else if (phase === 'open') {
    frameStyle = {
      left: targetRect.left,
      top: targetRect.top,
      width: targetRect.width,
      height: targetRect.height,
      borderRadius: 20,
      opacity: 1,
      transform: 'scale(1)',
      transition: `left 450ms ${SPRING_EASE}, top 450ms ${SPRING_EASE}, width 450ms ${SPRING_EASE}, height 450ms ${SPRING_EASE}, border-radius 450ms ${SPRING_EASE}, opacity 250ms ease-out, transform 450ms ${SPRING_EASE}`,
    };
  } else if (closeRect) {
    frameStyle = {
      left: closeRect.left,
      top: closeRect.top,
      width: closeRect.width,
      height: closeRect.height,
      borderRadius: 12,
      opacity: 1,
      transform: 'scale(1)',
      transition:
        'left 300ms ease-out, top 300ms ease-out, width 300ms ease-out, height 300ms ease-out, border-radius 300ms ease-out',
    };
  } else {
    frameStyle = {
      left: targetRect.left,
      top: targetRect.top,
      width: targetRect.width,
      height: targetRect.height,
      borderRadius: 20,
      opacity: 0,
      transform: 'scale(0.92)',
      transition: 'opacity 300ms ease-out, transform 300ms ease-out',
    };
  }

  const controlsOpacity = phase === 'open' ? 1 : 0;
  const controlsTransition = prefersReducedMotion
    ? 'opacity 120ms ease-out'
    : 'opacity 250ms ease-out';

  return createPortal(
    <div
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label={`Image preview: ${currentAttachment.file.name}`}
      tabIndex={-1}
      onClick={triggerClose}
      className="fixed inset-0 z-50 focus:outline-none"
    >
      <div
        aria-hidden="true"
        style={{
          opacity: phase === 'open' ? 1 : 0,
          transition: prefersReducedMotion ? 'opacity 120ms ease-out' : 'opacity 300ms ease-out',
        }}
        className="pointer-events-none fixed inset-0 bg-black/80 backdrop-blur-md"
      />

      <div
        onClick={(event) => event.stopPropagation()}
        onTransitionEnd={(event) => {
          if (event.target === event.currentTarget && phase === 'closing') {
            finalizeClose();
          }
        }}
        style={frameStyle}
        className="fixed z-10 overflow-hidden border border-[#f4f4f4]/15 bg-[#0b0b0b] shadow-2xl"
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- blob URL for attached image modal preview */}
        <img
          src={currentAttachment.previewUrl}
          alt={currentAttachment.file.name}
          className="h-full w-full object-cover"
        />
      </div>

      <button
        ref={closeButtonRef}
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          triggerClose();
        }}
        aria-label="Close image preview"
        style={{
          opacity: controlsOpacity,
          pointerEvents: phase === 'open' ? 'auto' : 'none',
          transition: controlsTransition,
        }}
        className="fixed right-5 top-5 z-20 flex h-9 w-9 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/15 bg-[#0b0b0b]/85 text-[#f4f4f4] backdrop-blur-sm transition-colors hover:bg-[#1a1a1a] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
      >
        <X className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
      </button>

      {attachments.length > 1 ? (
        <div
          onClick={(event) => event.stopPropagation()}
          style={{
            opacity: controlsOpacity,
            pointerEvents: phase === 'open' ? 'auto' : 'none',
            transition: controlsTransition,
          }}
          className="fixed bottom-6 left-1/2 z-20 flex -translate-x-1/2 items-center gap-3 rounded-full border border-[#f4f4f4]/15 bg-[#0b0b0b]/85 px-3 py-1.5 text-xs text-[#f4f4f4]/80 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={goPrev}
            aria-label="Previous image"
            className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/12 bg-[#141414] text-[#f4f4f4] hover:bg-[#1f1f1f] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
          >
            <ChevronLeft className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
          </button>
          <span>
            {activeIndex + 1} / {attachments.length}
          </span>
          <button
            type="button"
            onClick={goNext}
            aria-label="Next image"
            className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/12 bg-[#141414] text-[#f4f4f4] hover:bg-[#1f1f1f] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
          >
            <ChevronRight className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
      ) : null}
    </div>,
    document.body,
  );
}

export const PromptInput = React.forwardRef<HTMLDivElement, PromptInputProps>(function PromptInput(
  {
    value,
    defaultValue = '',
    onChange,
    onSubmit,
    placeholder = 'Ask anything...',
    disabled = false,
    autoFocus = false,
    maxAttachments = INGEST_LIMITS.MAX_FILES,
    model,
    defaultModel = MODEL_PROFILES.everyday.label,
    onModelChange,
    availableModels,
    effort,
    defaultEffort = 'Low',
    onEffortChange,
    supportedEfforts,
    onAttachmentsChange,
    isStreaming = false,
    onStopGeneration,
    isVoiceActive = false,
    onVoiceToggle,
    voiceOverlay,
    className,
    style,
    onDragEnter,
    onDragOver,
    onDragLeave,
    onDrop,
    ...rest
  },
  ref,
) {
  const prefersReducedMotion = usePrefersReducedMotion();

  const isValueControlled = value !== undefined;
  const isModelControlled = model !== undefined;
  const isEffortControlled = effort !== undefined;

  const [internalValue, setInternalValue] = useState(defaultValue);
  const [internalModel, setInternalModel] = useState<ModelName>(defaultModel);
  const [internalEffort, setInternalEffort] = useState<EffortLevel>(defaultEffort);
  const [attachments, setAttachments] = useState<PromptAttachment[]>([]);
  const [closingAttachments, setClosingAttachments] = useState<PromptAttachment[]>([]);
  const [isFocused, setIsFocused] = useState(false);
  const [isModelMenuOpen, setIsModelMenuOpen] = useState(false);
  const [hoverStyle, setHoverStyle] = useState<{ top: number; height: number; opacity: number }>({
    top: 0,
    height: 0,
    opacity: 0,
  });
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const [galleryActiveId, setGalleryActiveId] = useState<string | null>(null);
  const [textareaHeight, setTextareaHeight] = useState<number>(56);
  const [isSmoothResize, setIsSmoothResize] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);
  const [dragItemCount, setDragItemCount] = useState(0);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const modelPopoverRef = useRef<HTMLDivElement | null>(null);
  const modelTriggerRef = useRef<HTMLButtonElement | null>(null);
  const topFadeRef = useRef<HTMLDivElement | null>(null);
  const bottomFadeRef = useRef<HTMLDivElement | null>(null);
  const attachmentsRef = useRef<PromptAttachment[]>([]);
  const closingAttachmentsRef = useRef<PromptAttachment[]>([]);
  const thumbRefs = useRef<Map<string, HTMLButtonElement | null>>(new Map());
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const recordingTimerRef = useRef<number | null>(null);
  const voiceSessionRef = useRef(0);
  const trayExitTimerRef = useRef<number | null>(null);
  const smoothResizeTimerRef = useRef<number | null>(null);
  const isSubmittingRef = useRef(false);
  const dragDepthRef = useRef(0);

  const currentValue = isValueControlled ? value : internalValue;
  const currentModel = isModelControlled ? model : internalModel;
  const currentEffort = isEffortControlled ? effort : internalEffort;

  const currentValueRef = useRef(currentValue);
  currentValueRef.current = currentValue;

  const assignContainerRef = useCallback(
    (node: HTMLDivElement | null) => {
      containerRef.current = node;
      if (typeof ref === 'function') {
        ref(node);
      } else if (ref) {
        ref.current = node;
      }
    },
    [ref],
  );

  const registerThumbRef = useCallback((id: string, node: HTMLButtonElement | null) => {
    if (node) {
      thumbRefs.current.set(id, node);
    } else {
      thumbRefs.current.delete(id);
    }
  }, []);

  useEffect(() => {
    attachmentsRef.current = attachments;
  }, [attachments]);

  useEffect(() => {
    closingAttachmentsRef.current = closingAttachments;
  }, [closingAttachments]);

  const finalizeTrayExit = useCallback(() => {
    if (trayExitTimerRef.current !== null) {
      window.clearTimeout(trayExitTimerRef.current);
      trayExitTimerRef.current = null;
    }
    const exiting = closingAttachmentsRef.current;
    if (exiting.length > 0) {
      for (const item of exiting) {
        URL.revokeObjectURL(item.previewUrl);
      }
      closingAttachmentsRef.current = [];
      setClosingAttachments([]);
    }
  }, []);

  const cleanupFallbackRecorder = useCallback(() => {
    if (recordingTimerRef.current !== null) {
      window.clearTimeout(recordingTimerRef.current);
      recordingTimerRef.current = null;
    }
    const recorder = mediaRecorderRef.current;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      if (recorder.state !== 'inactive') {
        try {
          recorder.stop();
        } catch {
          // Ignore already-stopped MediaRecorder errors
        }
      }
      mediaRecorderRef.current = null;
    }
    audioChunksRef.current = [];
    const stream = micStreamRef.current;
    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
      micStreamRef.current = null;
    }
  }, []);

  useEffect(() => {
    const activeVoiceSession = voiceSessionRef;
    return () => {
      activeVoiceSession.current += 1;
      if (trayExitTimerRef.current !== null) {
        window.clearTimeout(trayExitTimerRef.current);
        trayExitTimerRef.current = null;
      }
      if (smoothResizeTimerRef.current !== null) {
        window.clearTimeout(smoothResizeTimerRef.current);
        smoothResizeTimerRef.current = null;
      }
      for (const item of attachmentsRef.current) {
        URL.revokeObjectURL(item.previewUrl);
      }
      for (const item of closingAttachmentsRef.current) {
        URL.revokeObjectURL(item.previewUrl);
      }
      cleanupFallbackRecorder();
    };
  }, [cleanupFallbackRecorder]);

  const showVoiceOverlay = Boolean(isVoiceActive && voiceOverlay);
  const hasText = currentValue.trim().length > 0;
  const hasAttachments = attachments.length > 0;
  const trayOpen = hasAttachments && !showVoiceOverlay;
  const hasUnsentContent = hasText || hasAttachments;

  const expanded =
    isFocused ||
    currentValue.length > 0 ||
    hasAttachments ||
    isModelMenuOpen ||
    isStreaming ||
    isVoiceActive ||
    isRecording;

  const prevExpandedRef = useRef(expanded);
  const prevTrayOpenRef = useRef(trayOpen);

  const triggerSmoothResize = useCallback(() => {
    setIsSmoothResize(true);
    if (smoothResizeTimerRef.current !== null) {
      window.clearTimeout(smoothResizeTimerRef.current);
    }
    smoothResizeTimerRef.current = window.setTimeout(() => {
      setIsSmoothResize(false);
      smoothResizeTimerRef.current = null;
    }, 180);
  }, []);

  const setValue = useCallback(
    (next: string) => {
      if (!isValueControlled) {
        setInternalValue(next);
      }
      onChange?.(next);
    },
    [isValueControlled, onChange],
  );

  const updateScrollFades = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    const showTop = el.scrollTop > 2;
    const showBottom = el.scrollTop + el.clientHeight < el.scrollHeight - 2;
    if (topFadeRef.current) {
      topFadeRef.current.style.opacity = showTop ? '1' : '0';
    }
    if (bottomFadeRef.current) {
      bottomFadeRef.current.style.opacity = showBottom ? '1' : '0';
    }
  }, []);

  useLayoutEffect(() => {
    const structuralChanged =
      prevExpandedRef.current !== expanded || prevTrayOpenRef.current !== trayOpen;

    if (structuralChanged) {
      prevExpandedRef.current = expanded;
      prevTrayOpenRef.current = trayOpen;
      if (smoothResizeTimerRef.current !== null) {
        window.clearTimeout(smoothResizeTimerRef.current);
        smoothResizeTimerRef.current = null;
      }
      setIsSmoothResize(false);
    }

    if (showVoiceOverlay) return;
    const el = textareaRef.current;
    if (!el) return;

    let nextHeight: number;
    if (!expanded) {
      el.style.height = '56px';
      nextHeight = 56;
    } else {
      el.style.height = 'auto';
      nextHeight = Math.min(Math.max(el.scrollHeight, 68), 160);
      el.style.height = `${nextHeight}px`;
    }

    updateScrollFades();

    if (nextHeight !== textareaHeight) {
      if (!structuralChanged) {
        triggerSmoothResize();
      }
      setTextareaHeight(nextHeight);
    }
  }, [
    currentValue,
    expanded,
    showVoiceOverlay,
    textareaHeight,
    trayOpen,
    triggerSmoothResize,
    updateScrollFades,
  ]);

  // Fallback timer for tray exit animation
  useEffect(() => {
    if (trayOpen || closingAttachments.length === 0) return undefined;
    const delay = prefersReducedMotion ? 16 : 420;
    trayExitTimerRef.current = window.setTimeout(finalizeTrayExit, delay);
    return () => {
      if (trayExitTimerRef.current !== null) {
        window.clearTimeout(trayExitTimerRef.current);
        trayExitTimerRef.current = null;
      }
    };
  }, [closingAttachments.length, finalizeTrayExit, prefersReducedMotion, trayOpen]);

  useEffect(() => {
    if (!isModelMenuOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (modelPopoverRef.current?.contains(target) || modelTriggerRef.current?.contains(target)) {
        return;
      }
      setIsModelMenuOpen(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setIsModelMenuOpen(false);
        modelTriggerRef.current?.focus();
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isModelMenuOpen]);

  useEffect(() => {
    attachmentsRef.current = attachments;
    onAttachmentsChange?.(attachments.map((item) => item.file));
  }, [attachments, onAttachmentsChange]);

  const addFiles = useCallback(
    (fileList: FileList | File[]) => {
      const incoming = Array.from(fileList);
      if (incoming.length === 0) return;

      const existingFiles = attachmentsRef.current.map((item) => item.file);
      const validation = validateIngestFilesPartial(incoming, existingFiles);
      const rejectedMessage =
        validation.rejected.length > 0
          ? validation.rejected.map((item) => item.reason).join(' ')
          : null;

      if (rejectedMessage) {
        setAttachmentError(rejectedMessage);
        toast.error(rejectedMessage);
      } else {
        setAttachmentError(null);
      }

      if (validation.accepted.length === 0) {
        return;
      }

      if (validation.accepted.length > maxAttachments) {
        const msg = `You can attach at most ${maxAttachments} files per upload.`;
        setAttachmentError(msg);
        toast.error(msg);
        return;
      }

      // Cancel mid-exit tray cleanup if a new attachment arrives during closing animation
      if (closingAttachmentsRef.current.length > 0) {
        finalizeTrayExit();
      }

      const existingSet = new Set(existingFiles);
      const newlyAddedFiles = validation.accepted.filter((file) => !existingSet.has(file));
      if (newlyAddedFiles.length === 0) return;

      const nextItems: PromptAttachment[] = newlyAddedFiles.map((file) => ({
        id: createAttachmentId(),
        file,
        previewUrl: '',
        kind: 'document',
      }));

      if (existingFiles.length > 0) {
        triggerSmoothResize();
      }

      setAttachments((prev) => [...prev, ...nextItems]);
    },
    [finalizeTrayExit, maxAttachments, triggerSmoothResize],
  );

  const handleFileInputChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    if (event.target.files) {
      addFiles(event.target.files);
    }
    event.target.value = '';
  };

  const handleRemoveAttachment = useCallback(
    (id: string) => {
      const current = attachmentsRef.current;
      const target = current.find((item) => item.id === id);
      if (!target) return;

      setAttachmentError(null);
      if (current.length === 1) {
        // Final attachment removed: retain visual shell until tray exit finishes
        if (closingAttachmentsRef.current.length > 0) {
          finalizeTrayExit();
        }
        closingAttachmentsRef.current = current;
        setClosingAttachments(current);
        setAttachments([]);
      } else {
        triggerSmoothResize();
        if (target.previewUrl) {
          URL.revokeObjectURL(target.previewUrl);
        }
        setAttachments((prev) => prev.filter((item) => item.id !== id));
      }

      setGalleryActiveId((prev) => (prev === id ? null : prev));
    },
    [finalizeTrayExit, triggerSmoothResize],
  );

  const clearAllAttachmentsWithExit = useCallback(() => {
    const current = attachmentsRef.current;
    if (current.length === 0) return;
    setAttachmentError(null);
    if (closingAttachmentsRef.current.length > 0) {
      finalizeTrayExit();
    }
    closingAttachmentsRef.current = current;
    setClosingAttachments(current);
    setAttachments([]);
  }, [finalizeTrayExit]);

  const modelOptions = useMemo(() => {
    if (availableModels && availableModels.length > 0) {
      return availableModels.map((item) => ({
        id: item.id,
        label: (item.label || profileIdToModelLabel(item.id)) as ModelName,
        enabled: item.enabled,
        unavailableReason: item.unavailable_reason ?? null,
      }));
    }
    return MODELS.map((label) => ({
      id: modelLabelToProfileId(label),
      label,
      enabled: true,
      unavailableReason: null as string | null,
    }));
  }, [availableModels]);

  const handleSelectModel = (nextProfile: ModelProfileId, enabled = true) => {
    if (!enabled) return;
    const nextModel = profileIdToModelLabel(nextProfile);
    if (!isModelControlled) {
      setInternalModel(nextModel);
    }
    onModelChange?.(nextModel);
    setIsModelMenuOpen(false);
    modelTriggerRef.current?.focus();
  };

  const allowedEffortLabels = useMemo(() => {
    if (supportedEfforts && supportedEfforts.length > 0) {
      const mapped = supportedEfforts.map(apiValueToEffortLabel);
      return mapped.length > 0 ? mapped : EFFORT_LEVELS;
    }
    return EFFORT_LEVELS;
  }, [supportedEfforts]);

  const handleCycleEffort = () => {
    const idx = allowedEffortLabels.indexOf(currentEffort);
    const nextEffort = allowedEffortLabels[(idx + 1) % allowedEffortLabels.length];
    if (!isEffortControlled) {
      setInternalEffort(nextEffort);
    }
    onEffortChange?.(nextEffort);
  };

  const handleSubmit = useCallback(async () => {
    if (disabled || !hasUnsentContent || isSubmittingRef.current) return;

    isSubmittingRef.current = true;
    const files = attachmentsRef.current.map((item) => item.file);

    try {
      const result = await Promise.resolve(
        onSubmit?.({
          text: currentValue.trim(),
          model: currentModel,
          modelProfile: modelLabelToProfileId(currentModel),
          effort: currentEffort,
          effortValue: effortLabelToApiValue(currentEffort),
          attachments: files,
        }),
      );

      if (result === false) {
        return;
      }

      if (!isValueControlled) {
        setInternalValue('');
      }
      if (attachmentsRef.current.length > 0) {
        clearAllAttachmentsWithExit();
      }
      setGalleryActiveId(null);
    } catch {
      // Preserve draft text and attachments when submission rejects.
    } finally {
      isSubmittingRef.current = false;
    }
  }, [
    clearAllAttachmentsWithExit,
    currentEffort,
    currentModel,
    currentValue,
    disabled,
    hasUnsentContent,
    isValueControlled,
    onSubmit,
  ]);

  const stopFallbackVoiceRecording = useCallback(
    async (sessionId: number) => {
      if (sessionId !== voiceSessionRef.current) return;
      if (recordingTimerRef.current !== null) {
        window.clearTimeout(recordingTimerRef.current);
        recordingTimerRef.current = null;
      }

      const recorder = mediaRecorderRef.current;
      const chunks = audioChunksRef.current;
      mediaRecorderRef.current = null;
      setIsRecording(false);

      let rawBlob: Blob | null = null;
      if (recorder) {
        rawBlob = await stopMediaRecorderToBlob(recorder, chunks);
      }
      cleanupFallbackRecorder();
      if (sessionId !== voiceSessionRef.current) return;

      if (!rawBlob || rawBlob.size === 0) {
        setVoiceError('No audio was recorded. Please try again.');
        return;
      }

      setIsTranscribing(true);
      try {
        const wavBlob = await blobTo16kMonoWav(rawBlob);
        if (sessionId !== voiceSessionRef.current) return;
        const result = await transcribeAudio(wavBlob);
        if (sessionId !== voiceSessionRef.current) return;
        const trimmed = result.text.trim();
        if (!trimmed) {
          setVoiceError('No speech was detected. Please try again.');
          return;
        }
        const existing = currentValueRef.current.trim();
        setValue(existing ? `${existing} ${trimmed}` : trimmed);
      } catch (err) {
        if (sessionId !== voiceSessionRef.current) return;
        const msg =
          err instanceof Error && err.message.trim()
            ? err.message
            : 'Voice transcription failed. Please try again.';
        setVoiceError(msg);
      } finally {
        if (sessionId === voiceSessionRef.current) {
          setIsTranscribing(false);
        }
      }
    },
    [cleanupFallbackRecorder, setValue],
  );

  const toggleFallbackVoiceRecording = useCallback(() => {
    if (isTranscribing) return;
    setVoiceError(null);

    if (isRecording) {
      void stopFallbackVoiceRecording(voiceSessionRef.current);
      return;
    }

    const hasMic =
      typeof navigator !== 'undefined' &&
      typeof navigator.mediaDevices?.getUserMedia === 'function' &&
      typeof MediaRecorder !== 'undefined';

    if (!hasMic) {
      setVoiceError('Microphone capture is not supported in this browser.');
      return;
    }

    const sessionId = voiceSessionRef.current + 1;
    voiceSessionRef.current = sessionId;
    cleanupFallbackRecorder();
    audioChunksRef.current = [];
    setIsRecording(true);

    recordingTimerRef.current = window.setTimeout(() => {
      if (sessionId === voiceSessionRef.current) {
        void stopFallbackVoiceRecording(sessionId);
      }
    }, MAX_VOICE_RECORDING_SECONDS * 1000);

    void navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then((stream) => {
        if (sessionId !== voiceSessionRef.current) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        micStreamRef.current = stream;

        const mimeType = pickSupportedAudioMimeType();
        const recorder = mimeType
          ? new MediaRecorder(stream, { mimeType })
          : new MediaRecorder(stream);
        mediaRecorderRef.current = recorder;

        recorder.ondataavailable = (event: BlobEvent) => {
          if (sessionId !== voiceSessionRef.current) return;
          if (event.data && event.data.size > 0) {
            audioChunksRef.current.push(event.data);
          }
        };

        recorder.onerror = () => {
          if (sessionId !== voiceSessionRef.current) return;
          cleanupFallbackRecorder();
          setIsRecording(false);
          setVoiceError('Audio recording failed. Please try again.');
        };

        recorder.start(250);
      })
      .catch((err) => {
        if (sessionId !== voiceSessionRef.current) return;
        cleanupFallbackRecorder();
        setIsRecording(false);
        setVoiceError(formatMicrophoneError(err));
      });
  }, [cleanupFallbackRecorder, isRecording, isTranscribing, stopFallbackVoiceRecording]);

  const actionMode: 'send' | 'stop-streaming' | 'stop-recording' | 'voice' = useMemo(() => {
    if (hasUnsentContent) return 'send';
    if (isStreaming) return 'stop-streaming';
    if (isVoiceActive || isRecording) return 'stop-recording';
    return 'voice';
  }, [hasUnsentContent, isRecording, isStreaming, isVoiceActive]);

  const actionAriaLabel =
    actionMode === 'send'
      ? 'Send prompt'
      : actionMode === 'stop-streaming'
        ? 'Stop generation'
        : actionMode === 'stop-recording'
          ? 'Stop recording'
          : 'Use voice input';

  const handleActionClick = () => {
    if (actionMode === 'send') {
      void handleSubmit();
      return;
    }
    if (actionMode === 'stop-streaming') {
      onStopGeneration?.();
      return;
    }
    if (onVoiceToggle) {
      onVoiceToggle();
      return;
    }
    toggleFallbackVoiceRecording();
  };

  const handleTextareaKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      if (hasUnsentContent && !disabled) {
        event.preventDefault();
        void handleSubmit();
      }
    }
  };

  const handleTextareaPaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (disabled) return;
    const files = event.clipboardData?.files;
    if (files && files.length > 0) {
      event.preventDefault();
      addFiles(files);
    }
  };

  const handleDragEnter = (event: React.DragEvent<HTMLDivElement>) => {
    onDragEnter?.(event);
    if (disabled) return;
    const count = getDragFileCount(event.dataTransfer);
    if (count === 0) return;
    event.preventDefault();
    dragDepthRef.current += 1;
    setIsDragOver(true);
    setDragItemCount((prev) => Math.max(prev, count));
  };

  const handleDragOver = (event: React.DragEvent<HTMLDivElement>) => {
    onDragOver?.(event);
    if (disabled) return;
    const count = getDragFileCount(event.dataTransfer);
    if (count === 0) return;
    event.preventDefault();
    if (event.dataTransfer) {
      event.dataTransfer.dropEffect = 'copy';
    }
    if (!isDragOver) {
      setIsDragOver(true);
    }
    setDragItemCount((prev) => Math.max(prev, count));
  };

  const handleDragLeave = (event: React.DragEvent<HTMLDivElement>) => {
    onDragLeave?.(event);
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) {
      setIsDragOver(false);
      setDragItemCount(0);
    }
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    onDrop?.(event);
    event.preventDefault();
    dragDepthRef.current = 0;
    setIsDragOver(false);
    setDragItemCount(0);
    if (disabled) return;
    if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
      addFiles(event.dataTransfer.files);
    }
  };

  const showDragOverlay = isDragOver && !disabled && !showVoiceOverlay;
  const renderedAttachments = hasAttachments ? attachments : closingAttachments;
  const imageAttachments = useMemo(
    () => attachments.filter((item) => item.kind !== 'document'),
    [attachments],
  );

  const outerWidthTransition = prefersReducedMotion
    ? 'none'
    : isSmoothResize
      ? 'max-width 150ms ease-out'
      : `max-width 400ms ${SPRING_EASE}`;

  const trayHeightTransition = prefersReducedMotion
    ? 'none'
    : isSmoothResize
      ? 'height 150ms ease-out'
      : `height 400ms ${SPRING_EASE}`;

  const trayPanelTransition = prefersReducedMotion
    ? 'none'
    : isSmoothResize
      ? 'transform 150ms ease-out, opacity 150ms ease-out'
      : `transform 400ms ${SPRING_EASE}, opacity 400ms ease-out`;

  const cardTransition = prefersReducedMotion
    ? 'none'
    : isSmoothResize
      ? 'min-height 150ms ease-out, border-color 150ms ease-out, box-shadow 150ms ease-out'
      : `min-height 400ms ${SPRING_EASE}, border-color 400ms ${SPRING_EASE}, box-shadow 400ms ${SPRING_EASE}`;

  return (
    <div
      ref={assignContainerRef}
      data-state={expanded ? 'expanded' : 'compact'}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      onFocusCapture={() => setIsFocused(true)}
      onBlurCapture={(event) => {
        const nextFocused = event.relatedTarget as Node | null;
        if (!event.currentTarget.contains(nextFocused)) {
          setIsFocused(false);
        }
      }}
      style={{
        maxWidth: expanded ? 960 : 640,
        width: '100%',
        transition: outerWidthTransition,
        ...style,
      }}
      className={cn('relative flex w-full flex-col', className)}
      {...rest}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept={INGEST_LIMITS.ACCEPT_ATTR}
        multiple
        tabIndex={-1}
        onChange={handleFileInputChange}
        aria-label="Attach files"
        className="hidden"
      />

      {/* Sibling z-0 independent attachment tray (slides behind z-10 input card) */}
      <div
        aria-hidden={!trayOpen}
        onTransitionEnd={(event) => {
          if (
            event.target === event.currentTarget &&
            event.propertyName === 'height' &&
            !trayOpen &&
            closingAttachmentsRef.current.length > 0
          ) {
            finalizeTrayExit();
          }
        }}
        style={{
          height: trayOpen ? 120 : 0,
          transition: trayHeightTransition,
        }}
        className={cn('relative z-0 overflow-hidden', !trayOpen && 'pointer-events-none')}
      >
        {renderedAttachments.length > 0 ? (
          <div
            style={{
              position: 'absolute',
              bottom: -8,
              left: 20,
              right: 20,
              height: 120,
              transform: trayOpen ? 'translateY(0)' : 'translateY(100%)',
              opacity: trayOpen ? 1 : 0,
              transition: trayPanelTransition,
            }}
            className="flex items-start gap-2 overflow-x-auto rounded-t-2xl border border-b-0 border-border bg-muted px-3 pb-3 pt-2.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            {renderedAttachments.map((attachment, index) =>
              attachment.kind === 'document' ? (
                <DocumentAttachmentTile
                  key={attachment.id}
                  file={attachment.file}
                  index={index}
                  interactive={trayOpen}
                  onRemove={() => handleRemoveAttachment(attachment.id)}
                />
              ) : (
                <AttachmentThumb
                  key={attachment.id}
                  attachment={attachment}
                  index={index}
                  interactive={trayOpen}
                  buttonRef={(node) => registerThumbRef(attachment.id, node)}
                  onRemove={() => handleRemoveAttachment(attachment.id)}
                  onOpen={(id) => setGalleryActiveId(id)}
                />
              ),
            )}
            {renderedAttachments.length > 1 ? (
              <div
                data-attachment-stack-count={renderedAttachments.length}
                className="ml-auto flex shrink-0 items-center gap-1.5 self-center rounded-full border border-[#f4f4f4]/14 bg-[#14141c]/90 px-2.5 py-1 text-[11px] font-medium text-[#f4f4f4]/80 shadow-sm"
              >
                <span
                  className="relative flex h-3.5 w-4 items-center justify-center"
                  aria-hidden="true"
                >
                  <span className="absolute h-2.5 w-2.5 -translate-x-0.5 -rotate-6 rounded-[3px] border border-[#f4f4f4]/25 bg-[#1c1c28]" />
                  <span className="relative h-2.5 w-2.5 translate-x-0.5 rotate-6 rounded-[3px] border border-[#857DFF]/50 bg-[#252538]" />
                </span>
                <span className="tabular-nums">{renderedAttachments.length} files</span>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Main input card (z-10, height independent of attachments) */}
      <div
        onClick={(event) => {
          if (showVoiceOverlay) return;
          const target = event.target as HTMLElement;
          if (target.closest('button, a, input, [role="listbox"]')) return;
          textareaRef.current?.focus();
        }}
        style={{
          minHeight: expanded ? Math.max(116, textareaHeight + 48) : 58,
          borderRadius: 24,
          overflow: expanded ? 'visible' : 'hidden',
          transition: cardTransition,
        }}
        className={cn(
          'relative z-10 w-full rounded-[24px] border border-[#f4f4f4]/12 bg-[var(--color-card,#0b0b0b)] text-[#f4f4f4] shadow-[0_12px_40px_rgba(0,0,0,0.45)]',
          expanded && 'border-[#f4f4f4]/20 shadow-[0_18px_50px_rgba(0,0,0,0.6)]',
          showDragOverlay && 'border-[#857DFF]/60 shadow-[0_18px_50px_rgba(133,125,255,0.22)]',
          disabled && 'opacity-70',
        )}
      >
        {showDragOverlay ? (
          <div
            data-drag-stacking="true"
            data-drag-count={dragItemCount}
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center gap-3 rounded-[24px] border border-dashed border-[#857DFF]/60 bg-[#0b0b0b]/88 px-4 backdrop-blur-md"
          >
            <div className="relative flex h-9 w-11 shrink-0 items-center justify-center">
              {dragItemCount > 1 ? (
                <>
                  <span
                    className={cn(
                      'absolute h-7 w-7 -translate-x-2 -rotate-12 scale-90 rounded-lg border border-[#f4f4f4]/20 bg-[#1c1c28]/85 opacity-75 shadow-sm',
                      !prefersReducedMotion && 'transition-transform duration-200',
                    )}
                  />
                  {dragItemCount > 2 ? (
                    <span
                      className={cn(
                        'absolute h-7 w-7 translate-x-2 rotate-12 scale-95 rounded-lg border border-[#f4f4f4]/22 bg-[#222233]/90 opacity-85 shadow-sm',
                        !prefersReducedMotion && 'transition-transform duration-200',
                      )}
                    />
                  ) : null}
                </>
              ) : null}
              <span className="relative z-10 flex h-7 w-7 items-center justify-center rounded-lg border border-[#857DFF]/50 bg-[#171726] text-[#f4f4f4] shadow-md">
                {dragItemCount > 1 ? (
                  <span className="text-[11px] font-semibold tabular-nums">{dragItemCount}</span>
                ) : (
                  <Paperclip className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
                )}
              </span>
            </div>
            <span className="text-xs font-medium text-[#f4f4f4]">
              {dragItemCount > 1 ? `Drop ${dragItemCount} files to attach` : 'Drop file to attach'}
            </span>
          </div>
        ) : null}
        {showVoiceOverlay ? (
          <div className="animate-in w-full overflow-hidden rounded-[24px] motion-reduce:animate-none">
            {voiceOverlay}
          </div>
        ) : (
          <>
            {/* Auto-resizing textarea with top/bottom scroll fades */}
            <div className="relative w-full">
              <div
                ref={topFadeRef}
                aria-hidden="true"
                className="pointer-events-none absolute inset-x-0 top-0 z-10 h-4 rounded-t-[24px] bg-gradient-to-b from-[var(--color-card,#0b0b0b)] to-transparent opacity-0 transition-opacity duration-150"
              />
              <textarea
                ref={textareaRef}
                value={currentValue}
                onChange={(event) => {
                  if (voiceError) setVoiceError(null);
                  setValue(event.target.value);
                }}
                onKeyDown={handleTextareaKeyDown}
                onPaste={handleTextareaPaste}
                onScroll={updateScrollFades}
                placeholder={placeholder}
                aria-label="Prompt"
                autoFocus={autoFocus}
                disabled={disabled}
                rows={1}
                style={{
                  minHeight: expanded ? 68 : 56,
                  maxHeight: 160,
                  transition: prefersReducedMotion
                    ? 'none'
                    : isSmoothResize
                      ? 'min-height 150ms ease-out'
                      : `min-height 400ms ${SPRING_EASE}`,
                }}
                className={cn(
                  'block w-full resize-none overflow-y-auto bg-transparent pl-4 text-sm text-[#f4f4f4] placeholder:text-[#f4f4f4]/45 focus:outline-none [scrollbar-width:none] [&::-webkit-scrollbar]:hidden',
                  expanded ? 'pb-2 pt-3.5 pr-4 leading-relaxed' : 'py-4 pr-12 leading-[24px]',
                )}
              />
              <div
                ref={bottomFadeRef}
                aria-hidden="true"
                className="pointer-events-none absolute inset-x-0 bottom-0 z-10 h-4 bg-gradient-to-t from-[var(--color-card,#0b0b0b)] to-transparent opacity-0 transition-opacity duration-150"
              />
            </div>

            {/* Bottom actions toolbar (slides/fades in when expanded) */}
            <div
              style={{
                transitionTimingFunction: prefersReducedMotion ? undefined : SPRING_EASE,
              }}
              className={cn(
                'flex items-center justify-between gap-2 transition-[height,opacity,padding,transform] duration-300 motion-reduce:transition-none',
                expanded
                  ? 'h-10 translate-y-0 px-3 pb-2 pt-0.5 opacity-100 pointer-events-auto'
                  : 'h-0 -translate-y-1 overflow-hidden px-3 py-0 opacity-0 pointer-events-none',
              )}
            >
              <div className="relative flex min-w-0 items-center gap-1">
                {/* Attach files button */}
                <button
                  type="button"
                  disabled={disabled || attachments.length >= maxAttachments}
                  onClick={() => fileInputRef.current?.click()}
                  aria-label="Choose files to attach"
                  title={
                    attachments.length >= maxAttachments
                      ? `Maximum ${maxAttachments} files reached`
                      : 'Attach files'
                  }
                  className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full text-[#f4f4f4]/65 transition-colors duration-150 hover:bg-[#f4f4f4]/10 hover:text-[#f4f4f4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/35 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Paperclip className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
                </button>

                {/* Model selector trigger + popover */}
                <div className="relative">
                  <button
                    ref={modelTriggerRef}
                    type="button"
                    disabled={disabled}
                    aria-haspopup="listbox"
                    aria-expanded={isModelMenuOpen}
                    aria-label={`Select model (${currentModel})`}
                    onClick={() => {
                      setIsModelMenuOpen((prev) => !prev);
                      setHoverStyle((prev) => ({ ...prev, opacity: 0 }));
                    }}
                    className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs font-medium text-[#f4f4f4]/80 transition-colors duration-150 hover:bg-[#f4f4f4]/10 hover:text-[#f4f4f4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/35 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <ModelIcon />
                    <MorphingText text={currentModel} prefersReducedMotion={prefersReducedMotion} />
                    <ChevronDown
                      className={cn(
                        'h-3 w-3 shrink-0 text-[#f4f4f4]/50 transition-transform duration-200 motion-reduce:transition-none',
                        isModelMenuOpen && 'rotate-180',
                      )}
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                  </button>

                  {isModelMenuOpen ? (
                    <div
                      ref={modelPopoverRef}
                      role="listbox"
                      aria-label="Select model"
                      onMouseLeave={() => setHoverStyle((prev) => ({ ...prev, opacity: 0 }))}
                      style={{
                        transition: prefersReducedMotion
                          ? 'none'
                          : `opacity 180ms ease, transform 240ms ${SPRING_EASE}`,
                      }}
                      className="animate-in absolute bottom-full left-0 z-40 mb-2 w-64 origin-bottom-left rounded-2xl border border-border bg-popover p-1 shadow-xl motion-reduce:animate-none"
                    >
                      <div className="relative flex flex-col">
                        <div
                          aria-hidden="true"
                          style={{
                            top: hoverStyle.top,
                            height: hoverStyle.height,
                            opacity: hoverStyle.opacity,
                            transition: prefersReducedMotion
                              ? 'none'
                              : `top 200ms ${SPRING_EASE}, height 200ms ${SPRING_EASE}, opacity 140ms ease`,
                          }}
                          className="pointer-events-none absolute inset-x-0 rounded-xl bg-[#f4f4f4]/10"
                        />
                        {modelOptions.map((option) => {
                          const selected = option.id === modelLabelToProfileId(currentModel);
                          const updateHighlight = (el: HTMLButtonElement) => {
                            if (!option.enabled) return;
                            setHoverStyle({
                              top: el.offsetTop,
                              height: el.offsetHeight,
                              opacity: 1,
                            });
                          };

                          return (
                            <button
                              key={option.id}
                              type="button"
                              role="option"
                              aria-selected={selected}
                              aria-disabled={!option.enabled}
                              disabled={!option.enabled}
                              title={
                                !option.enabled && option.unavailableReason
                                  ? option.unavailableReason
                                  : undefined
                              }
                              onMouseEnter={(event) => updateHighlight(event.currentTarget)}
                              onFocus={(event) => updateHighlight(event.currentTarget)}
                              onClick={() => handleSelectModel(option.id, option.enabled)}
                              className={cn(
                                'relative z-10 flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-left text-xs transition-colors duration-150 focus:outline-none',
                                option.enabled ? 'cursor-pointer' : 'cursor-not-allowed opacity-45',
                                selected ? 'font-medium text-[#f4f4f4]' : 'text-[#f4f4f4]/75',
                              )}
                            >
                              <span className="flex min-w-0 flex-col">
                                <span className="flex items-center gap-2">
                                  <ModelIcon />
                                  <span className="truncate">{option.label}</span>
                                </span>
                                {!option.enabled && (
                                  <span className="pl-5 text-[10px] text-[#f4f4f4]/55">
                                    {option.unavailableReason || 'Unavailable'}
                                  </span>
                                )}
                              </span>
                              {selected ? (
                                <Check
                                  className="h-3.5 w-3.5 shrink-0 text-[#f4f4f4]"
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
                              ) : null}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ) : null}
                </div>

                {/* Effort cycler with tooltip */}
                <Tooltip.Provider delayDuration={150}>
                  <Tooltip.Root>
                    <Tooltip.Trigger asChild>
                      <button
                        type="button"
                        disabled={disabled}
                        onClick={handleCycleEffort}
                        aria-label={`Cycle effort level (${currentEffort})`}
                        title="Controls reasoning depth and token budget for substantive answers"
                        className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs font-medium text-[#f4f4f4]/75 transition-colors duration-150 hover:bg-[#f4f4f4]/10 hover:text-[#f4f4f4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/35 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        <DynamicBarsIcon
                          effort={currentEffort}
                          prefersReducedMotion={prefersReducedMotion}
                        />
                        <MorphingText
                          text={currentEffort}
                          prefersReducedMotion={prefersReducedMotion}
                        />
                      </button>
                    </Tooltip.Trigger>
                    <Tooltip.Portal>
                      <Tooltip.Content
                        side="top"
                        sideOffset={8}
                        collisionPadding={8}
                        className="z-50 max-w-xs rounded-lg border border-[var(--gx-border,#1e1e24)] bg-[var(--gx-composer,#0a0a0d)] px-3 py-1.5 text-xs text-[var(--gx-text,#e8eaed)] shadow-lg"
                      >
                        Controls reasoning depth and token budget for substantive answers
                        <Tooltip.Arrow className="fill-[var(--gx-composer,#0a0a0d)]" />
                      </Tooltip.Content>
                    </Tooltip.Portal>
                  </Tooltip.Root>
                </Tooltip.Provider>
              </div>
            </div>

            {/* Morphing Send / Voice / Stop action button (pinned bottom-right in both compact & expanded states) */}
            <button
              type="button"
              disabled={(disabled && actionMode !== 'stop-streaming') || isTranscribing}
              onClick={handleActionClick}
              aria-label={isTranscribing ? 'Transcribing voice input' : actionAriaLabel}
              style={{
                transitionTimingFunction: prefersReducedMotion ? undefined : SPRING_EASE,
              }}
              className={cn(
                'absolute z-20 flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full transition-all duration-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40 disabled:cursor-not-allowed disabled:opacity-40 motion-reduce:transition-none',
                expanded ? 'bottom-2 right-2' : 'bottom-3 right-2.5',
                actionMode === 'voice'
                  ? 'bg-[#f4f4f4]/10 text-[#f4f4f4] hover:bg-[#f4f4f4]/20'
                  : 'bg-[#f4f4f4] text-[#0b0b0b] hover:bg-white',
              )}
            >
              <span
                style={{
                  transitionTimingFunction: prefersReducedMotion ? undefined : SPRING_EASE,
                }}
                className={cn(
                  'absolute inset-0 flex items-center justify-center transition-all duration-300 motion-reduce:transition-none',
                  actionMode === 'send'
                    ? 'rotate-0 scale-100 opacity-100'
                    : 'pointer-events-none -rotate-45 scale-50 opacity-0',
                )}
              >
                <ArrowUpIcon />
              </span>
              <span
                style={{
                  transitionTimingFunction: prefersReducedMotion ? undefined : SPRING_EASE,
                }}
                className={cn(
                  'absolute inset-0 flex items-center justify-center transition-all duration-300 motion-reduce:transition-none',
                  actionMode === 'stop-streaming' || actionMode === 'stop-recording'
                    ? 'rotate-0 scale-100 opacity-100'
                    : 'pointer-events-none rotate-45 scale-50 opacity-0',
                )}
              >
                <StopIcon />
              </span>
              <span
                style={{
                  transitionTimingFunction: prefersReducedMotion ? undefined : SPRING_EASE,
                }}
                className={cn(
                  'absolute inset-0 flex items-center justify-center transition-all duration-300 motion-reduce:transition-none',
                  actionMode === 'voice'
                    ? 'rotate-0 scale-100 opacity-100'
                    : 'pointer-events-none rotate-45 scale-50 opacity-0',
                )}
              >
                <MicIcon />
              </span>
            </button>
          </>
        )}
      </div>

      {attachmentError && !showVoiceOverlay ? (
        <div
          role="alert"
          className="mt-2 flex items-center justify-between gap-2 rounded-xl border border-[#e5484d]/35 bg-[#e5484d]/10 px-3 py-1.5 text-xs text-[#fca5a5]"
        >
          <span>{attachmentError}</span>
          <button
            type="button"
            onClick={() => setAttachmentError(null)}
            aria-label="Dismiss attachment error"
            className="flex h-5 w-5 shrink-0 cursor-pointer items-center justify-center rounded-full text-[#fca5a5]/80 hover:bg-white/10 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
          >
            <X className="h-3 w-3" strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
      ) : null}

      {voiceError && !showVoiceOverlay ? (
        <div
          role="alert"
          className="mt-2 flex items-center justify-between gap-2 rounded-xl border border-[#e5484d]/35 bg-[#e5484d]/10 px-3 py-1.5 text-xs text-[#fca5a5]"
        >
          <span>{voiceError}</span>
          <button
            type="button"
            onClick={() => setVoiceError(null)}
            aria-label="Dismiss voice error"
            className="flex h-5 w-5 shrink-0 cursor-pointer items-center justify-center rounded-full text-[#fca5a5]/80 hover:bg-white/10 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
          >
            <X className="h-3 w-3" strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
      ) : null}

      {galleryActiveId && imageAttachments.some((item) => item.id === galleryActiveId) ? (
        <AttachmentGalleryModal
          attachments={imageAttachments}
          initialActiveId={galleryActiveId}
          thumbRefs={thumbRefs}
          prefersReducedMotion={prefersReducedMotion}
          onCloseComplete={() => setGalleryActiveId(null)}
        />
      ) : null}
    </div>
  );
});

PromptInput.displayName = 'PromptInput';
