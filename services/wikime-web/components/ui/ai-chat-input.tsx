'use client';

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Paperclip,
  Sparkles,
  X,
} from 'lucide-react';
import { cn } from '@/lib/utils';

export type ModelName = 'GPT 5.5' | 'Opus 4.8' | 'Gemini 3.5 Flash' | 'Composer 2.5' | 'GLM 5.2';

export type EffortLevel = 'Low' | 'Medium' | 'Max Effort';

export interface PromptAttachment {
  id: string;
  file: File;
  previewUrl: string;
}

export interface PromptSubmitData {
  text: string;
  model: ModelName;
  effort: EffortLevel;
  attachments: File[];
}

export interface PromptInputProps extends Omit<
  React.HTMLAttributes<HTMLDivElement>,
  'onSubmit' | 'onChange'
> {
  value?: string;
  defaultValue?: string;
  onChange?: (value: string) => void;
  onSubmit?: (data: PromptSubmitData) => void;
  placeholder?: string;
  disabled?: boolean;
  autoFocus?: boolean;
  maxAttachments?: number;
  model?: ModelName;
  defaultModel?: ModelName;
  onModelChange?: (model: ModelName) => void;
  effort?: EffortLevel;
  defaultEffort?: EffortLevel;
  onEffortChange?: (effort: EffortLevel) => void;
  isStreaming?: boolean;
  onStopGeneration?: () => void;
  isVoiceActive?: boolean;
  onVoiceToggle?: () => void;
  voiceOverlay?: React.ReactNode;
}

interface SpeechRecognitionAlternativeLike {
  readonly transcript: string;
  readonly confidence: number;
}

interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  item(index: number): SpeechRecognitionAlternativeLike;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionResultListLike {
  readonly length: number;
  item(index: number): SpeechRecognitionResultLike;
  [index: number]: SpeechRecognitionResultLike;
}

interface SpeechRecognitionEventLike extends Event {
  readonly resultIndex: number;
  readonly results: SpeechRecognitionResultListLike;
}

interface SpeechRecognitionErrorEventLike extends Event {
  readonly error: string;
}

interface SpeechRecognitionInstance {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionConstructor = new () => SpeechRecognitionInstance;

interface WindowWithSpeechRecognition extends Window {
  SpeechRecognition?: SpeechRecognitionConstructor;
  webkitSpeechRecognition?: SpeechRecognitionConstructor;
}

interface GalleryState {
  index: number;
  originRect: DOMRect;
}

const SPRING_EASE = 'cubic-bezier(0.175, 0.885, 0.32, 1.275)';

const MODELS: readonly ModelName[] = [
  'GPT 5.5',
  'Opus 4.8',
  'Gemini 3.5 Flash',
  'Composer 2.5',
  'GLM 5.2',
];

const EFFORT_LEVELS: readonly EffortLevel[] = ['Low', 'Medium', 'Max Effort'];

const MODEL_ICON_META: Record<ModelName, { src: string; monochrome: boolean }> = {
  'GPT 5.5': {
    src: 'https://unpkg.com/@lobehub/icons-static-svg@latest/icons/openai.svg',
    monochrome: true,
  },
  'Opus 4.8': {
    src: 'https://unpkg.com/@lobehub/icons-static-svg@latest/icons/claude-color.svg',
    monochrome: false,
  },
  'Gemini 3.5 Flash': {
    src: 'https://unpkg.com/@lobehub/icons-static-svg@latest/icons/gemini-color.svg',
    monochrome: false,
  },
  'Composer 2.5': {
    src: 'https://unpkg.com/@lobehub/icons-static-svg@latest/icons/cursor.svg',
    monochrome: true,
  },
  'GLM 5.2': {
    src: 'https://unpkg.com/@lobehub/icons-static-svg@latest/icons/zhipu-color.svg',
    monochrome: false,
  },
};

function getSpeechRecognitionConstructor(): SpeechRecognitionConstructor | null {
  if (typeof window === 'undefined') return null;
  const win = window as WindowWithSpeechRecognition;
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

function createAttachmentId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `att-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

function ArrowUpIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" className={cn('h-4 w-4', className)} aria-hidden="true">
      <path
        d="M8 13V3.25M8 3.25L3.75 7.5M8 3.25L12.25 7.5"
        stroke="currentColor"
        strokeWidth="1.75"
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
        y="2"
        width="4.5"
        height="7.5"
        rx="2.25"
        stroke="currentColor"
        strokeWidth="1.5"
      />
      <path
        d="M3.5 7.5C3.5 9.98528 5.51472 12 8 12C10.4853 12 12.5 9.98528 12.5 7.5M8 12V14.25"
        stroke="currentColor"
        strokeWidth="1.5"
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

function DynamicBarsIcon({ effort, className }: { effort: EffortLevel; className?: string }) {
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
            transition: `opacity 240ms ${SPRING_EASE}, transform 240ms ${SPRING_EASE}`,
            transformOrigin: `${bar.x + 1.125}px 14px`,
            transform: bar.active ? 'scaleY(1)' : 'scaleY(0.82)',
          }}
        />
      ))}
    </svg>
  );
}

function RemoteModelImg({
  src,
  alt,
  monochrome,
  className,
}: {
  src: string;
  alt: string;
  monochrome: boolean;
  className?: string;
}) {
  const [failed, setFailed] = useState(false);

  if (failed) {
    return (
      <Sparkles
        className={cn('h-3.5 w-3.5 shrink-0 text-[#f4f4f4]/80', className)}
        aria-hidden="true"
      />
    );
  }

  return (
    // eslint-disable-next-line @next/next/no-img-element -- external SVG icon mirrors and blob attachment previews are rendered directly
    <img
      src={src}
      alt={alt}
      width={14}
      height={14}
      onError={() => setFailed(true)}
      className={cn(
        'h-3.5 w-3.5 shrink-0 object-contain',
        monochrome && 'brightness-0 invert opacity-90',
        className,
      )}
    />
  );
}

function ModelIcon({ model, className }: { model: ModelName; className?: string }) {
  const meta = MODEL_ICON_META[model];
  return (
    <RemoteModelImg
      key={meta.src}
      src={meta.src}
      alt=""
      monochrome={meta.monochrome}
      className={className}
    />
  );
}

function MorphingText({ text, className }: { text: string; className?: string }) {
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
      setEntering(true);
      const raf = window.requestAnimationFrame(() => {
        setEntering(false);
      });
      return () => window.cancelAnimationFrame(raf);
    }
    return undefined;
  }, [text]);

  return (
    <span
      className={cn('relative inline-flex items-center overflow-hidden align-middle', className)}
      style={{
        width: measuredWidth !== null ? `${measuredWidth}px` : 'auto',
        transition: `width 280ms ${SPRING_EASE}`,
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
          transition: `opacity 240ms ease, transform 300ms ${SPRING_EASE}`,
        }}
      >
        {text}
      </span>
    </span>
  );
}

function AttachmentThumb({
  attachment,
  onRemove,
  onOpen,
}: {
  attachment: PromptAttachment;
  onRemove: () => void;
  onOpen: (originRect: DOMRect) => void;
}) {
  return (
    <div className="group relative h-12 w-12 shrink-0 rounded-xl border border-[#f4f4f4]/12 bg-[#141414]">
      <button
        type="button"
        onClick={(event) => onOpen(event.currentTarget.getBoundingClientRect())}
        aria-label={`Preview ${attachment.file.name}`}
        className="h-full w-full cursor-zoom-in overflow-hidden rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- blob URLs for local image previews are rendered directly */}
        <img
          src={attachment.previewUrl}
          alt={attachment.file.name}
          className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-105"
        />
      </button>
      <button
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          onRemove();
        }}
        aria-label={`Remove ${attachment.file.name}`}
        className="absolute -right-1.5 -top-1.5 flex h-4 w-4 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/20 bg-[#0b0b0b] text-[#f4f4f4] opacity-0 shadow-sm transition-opacity duration-150 group-hover:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
      >
        <X className="h-2.5 w-2.5" aria-hidden="true" />
      </button>
    </div>
  );
}

function AttachmentGalleryModal({
  attachments,
  galleryState,
  onSelectIndex,
  onClose,
}: {
  attachments: PromptAttachment[];
  galleryState: GalleryState;
  onSelectIndex: (index: number) => void;
  onClose: () => void;
}) {
  const frameRef = useRef<HTMLDivElement | null>(null);
  const [flipTransform, setFlipTransform] = useState<string>('translate(0px, 0px) scale(1)');
  const [isReady, setIsReady] = useState(false);

  const currentAttachment = attachments[galleryState.index];

  useLayoutEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;

    const targetRect = frame.getBoundingClientRect();
    if (targetRect.width > 0 && targetRect.height > 0 && galleryState.originRect.width > 0) {
      const originCenterX = galleryState.originRect.left + galleryState.originRect.width / 2;
      const originCenterY = galleryState.originRect.top + galleryState.originRect.height / 2;
      const targetCenterX = targetRect.left + targetRect.width / 2;
      const targetCenterY = targetRect.top + targetRect.height / 2;
      const dx = originCenterX - targetCenterX;
      const dy = originCenterY - targetCenterY;
      const scaleX = galleryState.originRect.width / targetRect.width;
      const scaleY = galleryState.originRect.height / targetRect.height;
      const scale = Math.min(scaleX, scaleY);

      setFlipTransform(`translate(${dx}px, ${dy}px) scale(${scale})`);
      setIsReady(false);

      const raf = window.requestAnimationFrame(() => {
        setIsReady(true);
        setFlipTransform('translate(0px, 0px) scale(1)');
      });
      return () => window.cancelAnimationFrame(raf);
    }

    setIsReady(true);
    setFlipTransform('translate(0px, 0px) scale(1)');
    return undefined;
  }, [galleryState.originRect]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      } else if (event.key === 'ArrowLeft' && attachments.length > 1) {
        event.preventDefault();
        onSelectIndex((galleryState.index - 1 + attachments.length) % attachments.length);
      } else if (event.key === 'ArrowRight' && attachments.length > 1) {
        event.preventDefault();
        onSelectIndex((galleryState.index + 1) % attachments.length);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [attachments.length, galleryState.index, onClose, onSelectIndex]);

  if (!currentAttachment || typeof document === 'undefined') {
    return null;
  }

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Image preview: ${currentAttachment.file.name}`}
      onClick={onClose}
      className={cn(
        'fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-6 backdrop-blur-md transition-opacity duration-200',
        isReady ? 'opacity-100' : 'opacity-90',
      )}
    >
      <div
        ref={frameRef}
        onClick={(event) => event.stopPropagation()}
        style={{
          transform: flipTransform,
          transition: isReady ? `transform 340ms ${SPRING_EASE}, opacity 200ms ease` : 'none',
        }}
        className="relative flex max-h-[82vh] max-w-[88vw] flex-col items-center overflow-hidden rounded-3xl border border-[#f4f4f4]/15 bg-[#0b0b0b] p-2 shadow-2xl"
      >
        <button
          type="button"
          onClick={onClose}
          aria-label="Close image preview"
          className="absolute right-4 top-4 z-10 flex h-8 w-8 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/15 bg-[#0b0b0b]/85 text-[#f4f4f4] backdrop-blur-sm transition-colors hover:bg-[#1a1a1a] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>

        {/* eslint-disable-next-line @next/next/no-img-element -- blob URL for attached image modal preview */}
        <img
          src={currentAttachment.previewUrl}
          alt={currentAttachment.file.name}
          className="max-h-[74vh] max-w-[82vw] rounded-2xl object-contain"
        />

        {attachments.length > 1 ? (
          <div className="mt-2 flex items-center gap-3 pb-1 text-xs text-[#f4f4f4]/70">
            <button
              type="button"
              onClick={() =>
                onSelectIndex((galleryState.index - 1 + attachments.length) % attachments.length)
              }
              aria-label="Previous image"
              className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/12 bg-[#141414] text-[#f4f4f4] hover:bg-[#1f1f1f]"
            >
              <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
            <span>
              {galleryState.index + 1} / {attachments.length}
            </span>
            <button
              type="button"
              onClick={() => onSelectIndex((galleryState.index + 1) % attachments.length)}
              aria-label="Next image"
              className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border border-[#f4f4f4]/12 bg-[#141414] text-[#f4f4f4] hover:bg-[#1f1f1f]"
            >
              <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
        ) : null}
      </div>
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
    maxAttachments = 6,
    model,
    defaultModel = 'GPT 5.5',
    onModelChange,
    effort,
    defaultEffort = 'Medium',
    onEffortChange,
    isStreaming = false,
    onStopGeneration,
    isVoiceActive = false,
    onVoiceToggle,
    voiceOverlay,
    className,
    style,
    ...rest
  },
  ref,
) {
  const isValueControlled = value !== undefined;
  const isModelControlled = model !== undefined;
  const isEffortControlled = effort !== undefined;

  const [internalValue, setInternalValue] = useState(defaultValue);
  const [internalModel, setInternalModel] = useState<ModelName>(defaultModel);
  const [internalEffort, setInternalEffort] = useState<EffortLevel>(defaultEffort);
  const [attachments, setAttachments] = useState<PromptAttachment[]>([]);
  const [isFocused, setIsFocused] = useState(false);
  const [isModelMenuOpen, setIsModelMenuOpen] = useState(false);
  const [hoverStyle, setHoverStyle] = useState<{ top: number; height: number; opacity: number }>({
    top: 0,
    height: 0,
    opacity: 0,
  });
  const [isRecording, setIsRecording] = useState(false);
  const [galleryState, setGalleryState] = useState<GalleryState | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const modelPopoverRef = useRef<HTMLDivElement | null>(null);
  const modelTriggerRef = useRef<HTMLButtonElement | null>(null);
  const topFadeRef = useRef<HTMLDivElement | null>(null);
  const bottomFadeRef = useRef<HTMLDivElement | null>(null);
  const attachmentsRef = useRef<PromptAttachment[]>([]);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);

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

  useEffect(() => {
    attachmentsRef.current = attachments;
  }, [attachments]);

  useEffect(() => {
    return () => {
      for (const item of attachmentsRef.current) {
        URL.revokeObjectURL(item.previewUrl);
      }
      recognitionRef.current?.abort();
      recognitionRef.current = null;
    };
  }, []);

  const showVoiceOverlay = Boolean(isVoiceActive && voiceOverlay);
  const hasText = currentValue.trim().length > 0;
  const hasAttachments = attachments.length > 0;
  const hasUnsentContent = hasText || hasAttachments;

  const expanded =
    isFocused ||
    currentValue.length > 0 ||
    hasAttachments ||
    isModelMenuOpen ||
    isStreaming ||
    isVoiceActive ||
    isRecording;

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
    if (showVoiceOverlay) return;
    const el = textareaRef.current;
    if (!el) return;
    if (!expanded) {
      el.style.height = '46px';
      updateScrollFades();
      return;
    }
    el.style.height = 'auto';
    const nextHeight = Math.min(Math.max(el.scrollHeight, 68), 160);
    el.style.height = `${nextHeight}px`;
    updateScrollFades();
  }, [currentValue, expanded, showVoiceOverlay, updateScrollFades]);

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

  const addImageFiles = useCallback(
    (fileList: FileList | File[]) => {
      const incoming = Array.from(fileList).filter((file) => file.type.startsWith('image/'));
      if (incoming.length === 0) return;

      setAttachments((prev) => {
        const remaining = Math.max(0, maxAttachments - prev.length);
        if (remaining === 0) return prev;
        const nextItems: PromptAttachment[] = incoming.slice(0, remaining).map((file) => ({
          id: createAttachmentId(),
          file,
          previewUrl: URL.createObjectURL(file),
        }));
        return [...prev, ...nextItems];
      });
    },
    [maxAttachments],
  );

  const handleFileInputChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    if (event.target.files) {
      addImageFiles(event.target.files);
    }
    event.target.value = '';
  };

  const handleRemoveAttachment = useCallback((id: string) => {
    setAttachments((prev) => {
      const target = prev.find((item) => item.id === id);
      if (target) {
        URL.revokeObjectURL(target.previewUrl);
      }
      return prev.filter((item) => item.id !== id);
    });
    setGalleryState((prev) => {
      if (!prev) return null;
      return null;
    });
  }, []);

  const handleSelectModel = (nextModel: ModelName) => {
    if (!isModelControlled) {
      setInternalModel(nextModel);
    }
    onModelChange?.(nextModel);
    setIsModelMenuOpen(false);
    modelTriggerRef.current?.focus();
  };

  const handleCycleEffort = () => {
    const idx = EFFORT_LEVELS.indexOf(currentEffort);
    const nextEffort = EFFORT_LEVELS[(idx + 1) % EFFORT_LEVELS.length];
    if (!isEffortControlled) {
      setInternalEffort(nextEffort);
    }
    onEffortChange?.(nextEffort);
  };

  const handleSubmit = useCallback(() => {
    if (disabled || !hasUnsentContent) return;

    const files = attachments.map((item) => item.file);
    const urlsToRevoke = attachments.map((item) => item.previewUrl);

    onSubmit?.({
      text: currentValue.trim(),
      model: currentModel,
      effort: currentEffort,
      attachments: files,
    });

    if (!isValueControlled) {
      setInternalValue('');
    }
    if (urlsToRevoke.length > 0) {
      for (const url of urlsToRevoke) {
        URL.revokeObjectURL(url);
      }
      setAttachments([]);
    }
    setGalleryState(null);
  }, [
    attachments,
    currentEffort,
    currentModel,
    currentValue,
    disabled,
    hasUnsentContent,
    isValueControlled,
    onSubmit,
  ]);

  const toggleFallbackVoiceRecording = useCallback(() => {
    if (isRecording) {
      recognitionRef.current?.stop();
      recognitionRef.current = null;
      setIsRecording(false);
      return;
    }

    const SpeechCtor = getSpeechRecognitionConstructor();
    if (!SpeechCtor) {
      return;
    }

    const recognition = new SpeechCtor();
    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.lang = 'en-US';

    recognition.onresult = (event) => {
      let transcript = '';
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        if (result && result[0]) {
          transcript += result[0].transcript;
        }
      }
      const trimmed = transcript.trim();
      if (trimmed) {
        const existing = currentValueRef.current.trim();
        setValue(existing ? `${existing} ${trimmed}` : trimmed);
      }
    };

    recognition.onerror = () => {
      setIsRecording(false);
      recognitionRef.current = null;
    };

    recognition.onend = () => {
      setIsRecording(false);
      recognitionRef.current = null;
    };

    recognitionRef.current = recognition;
    setIsRecording(true);
    try {
      recognition.start();
    } catch {
      setIsRecording(false);
      recognitionRef.current = null;
    }
  }, [isRecording, setValue]);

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
      handleSubmit();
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
        handleSubmit();
      }
    }
  };

  const handleTextareaPaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (disabled) return;
    const files = event.clipboardData?.files;
    if (files && files.length > 0) {
      const hasImages = Array.from(files).some((file) => file.type.startsWith('image/'));
      if (hasImages) {
        addImageFiles(files);
      }
    }
  };

  return (
    <div
      ref={assignContainerRef}
      data-state={expanded ? 'expanded' : 'compact'}
      onFocusCapture={() => setIsFocused(true)}
      onBlurCapture={(event) => {
        const nextFocused = event.relatedTarget as Node | null;
        if (!event.currentTarget.contains(nextFocused)) {
          setIsFocused(false);
        }
      }}
      onClick={(event) => {
        if (showVoiceOverlay) return;
        const target = event.target as HTMLElement;
        if (target.closest('button, a, input, [role="listbox"]')) return;
        textareaRef.current?.focus();
      }}
      style={{
        maxWidth: expanded ? 480 : 320,
        minHeight: expanded ? 116 : 48,
        borderRadius: 24,
        transitionTimingFunction: SPRING_EASE,
        ...style,
      }}
      className={cn(
        'relative w-full border border-[#f4f4f4]/12 bg-[var(--color-card,#0b0b0b)] text-[#f4f4f4] shadow-[0_12px_40px_rgba(0,0,0,0.45)] transition-[max-width,min-height,border-color,box-shadow] duration-400',
        expanded && 'border-[#f4f4f4]/20 shadow-[0_18px_50px_rgba(0,0,0,0.6)]',
        disabled && 'opacity-70',
        className,
      )}
      {...rest}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        multiple
        tabIndex={-1}
        onChange={handleFileInputChange}
        aria-label="Upload image attachments"
        className="hidden"
      />

      {showVoiceOverlay ? (
        <div className="animate-in w-full overflow-hidden rounded-[24px]">{voiceOverlay}</div>
      ) : (
        <>
          {/* Top sliding attachment drawer */}
          <div
            aria-hidden={!hasAttachments}
            style={{
              height: hasAttachments ? 68 : 0,
              opacity: hasAttachments ? 1 : 0,
              transition: `height 320ms ${SPRING_EASE}, opacity 200ms ease`,
            }}
            className="overflow-hidden"
          >
            <div className="flex h-[68px] items-center gap-2 overflow-x-auto px-3.5 pb-1 pt-2.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
              {attachments.map((attachment, index) => (
                <AttachmentThumb
                  key={attachment.id}
                  attachment={attachment}
                  onRemove={() => handleRemoveAttachment(attachment.id)}
                  onOpen={(originRect) => setGalleryState({ index, originRect })}
                />
              ))}
            </div>
          </div>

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
              onChange={(event) => setValue(event.target.value)}
              onKeyDown={handleTextareaKeyDown}
              onPaste={handleTextareaPaste}
              onScroll={updateScrollFades}
              placeholder={placeholder}
              aria-label="Prompt"
              autoFocus={autoFocus}
              disabled={disabled}
              rows={1}
              style={{
                minHeight: expanded ? 68 : 46,
                maxHeight: 160,
                transition: `min-height 320ms ${SPRING_EASE}`,
              }}
              className={cn(
                'block w-full resize-none overflow-y-auto bg-transparent pl-4 text-sm text-[#f4f4f4] placeholder:text-[#f4f4f4]/45 focus:outline-none [scrollbar-width:none] [&::-webkit-scrollbar]:hidden',
                expanded ? 'pb-2 pt-3.5 pr-4 leading-relaxed' : 'py-3 pr-12 leading-[22px]',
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
            style={{ transitionTimingFunction: SPRING_EASE }}
            className={cn(
              'flex items-center justify-between gap-2 transition-[height,opacity,padding,transform] duration-300',
              expanded
                ? 'h-10 translate-y-0 px-3 pb-2 pt-0.5 opacity-100 pointer-events-auto'
                : 'h-0 -translate-y-1 overflow-hidden px-3 py-0 opacity-0 pointer-events-none',
            )}
          >
            <div className="relative flex min-w-0 items-center gap-1">
              {/* Attach images button */}
              <button
                type="button"
                disabled={disabled || attachments.length >= maxAttachments}
                onClick={() => fileInputRef.current?.click()}
                aria-label="Attach images"
                title={
                  attachments.length >= maxAttachments
                    ? `Maximum ${maxAttachments} images reached`
                    : 'Attach images'
                }
                className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full text-[#f4f4f4]/65 transition-colors duration-150 hover:bg-[#f4f4f4]/10 hover:text-[#f4f4f4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/35 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <Paperclip className="h-3.5 w-3.5" aria-hidden="true" />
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
                  <ModelIcon model={currentModel} />
                  <MorphingText text={currentModel} />
                  <ChevronDown
                    className={cn(
                      'h-3 w-3 shrink-0 text-[#f4f4f4]/50 transition-transform duration-200',
                      isModelMenuOpen && 'rotate-180',
                    )}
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
                      transition: `opacity 180ms ease, transform 240ms ${SPRING_EASE}`,
                    }}
                    className="animate-in absolute bottom-full left-0 z-40 mb-2 w-52 origin-bottom-left rounded-2xl border border-[#f4f4f4]/14 bg-[#0b0b0b] p-1 shadow-[0_16px_40px_rgba(0,0,0,0.65)]"
                  >
                    <div className="relative flex flex-col">
                      <div
                        aria-hidden="true"
                        style={{
                          top: hoverStyle.top,
                          height: hoverStyle.height,
                          opacity: hoverStyle.opacity,
                          transition: `top 200ms ${SPRING_EASE}, height 200ms ${SPRING_EASE}, opacity 140ms ease`,
                        }}
                        className="pointer-events-none absolute inset-x-0 rounded-xl bg-[#f4f4f4]/10"
                      />
                      {MODELS.map((option) => {
                        const selected = option === currentModel;
                        const updateHighlight = (el: HTMLButtonElement) => {
                          setHoverStyle({
                            top: el.offsetTop,
                            height: el.offsetHeight,
                            opacity: 1,
                          });
                        };

                        return (
                          <button
                            key={option}
                            type="button"
                            role="option"
                            aria-selected={selected}
                            onMouseEnter={(event) => updateHighlight(event.currentTarget)}
                            onFocus={(event) => updateHighlight(event.currentTarget)}
                            onClick={() => handleSelectModel(option)}
                            className={cn(
                              'relative z-10 flex w-full cursor-pointer items-center justify-between rounded-xl px-2.5 py-2 text-left text-xs transition-colors duration-150 focus:outline-none',
                              selected ? 'font-medium text-[#f4f4f4]' : 'text-[#f4f4f4]/75',
                            )}
                          >
                            <span className="flex items-center gap-2">
                              <ModelIcon model={option} />
                              <span>{option}</span>
                            </span>
                            {selected ? (
                              <Check className="h-3.5 w-3.5 text-[#f4f4f4]" aria-hidden="true" />
                            ) : null}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ) : null}
              </div>

              {/* Effort cycler */}
              <button
                type="button"
                disabled={disabled}
                onClick={handleCycleEffort}
                aria-label={`Cycle effort level (${currentEffort})`}
                title="Cycle effort level"
                className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs font-medium text-[#f4f4f4]/75 transition-colors duration-150 hover:bg-[#f4f4f4]/10 hover:text-[#f4f4f4] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/35 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <DynamicBarsIcon effort={currentEffort} />
                <MorphingText text={currentEffort} />
              </button>
            </div>
          </div>

          {/* Morphing Send / Voice / Stop action button (pinned bottom-right in both compact & expanded states) */}
          <button
            type="button"
            disabled={disabled && actionMode !== 'stop-streaming'}
            onClick={handleActionClick}
            aria-label={actionAriaLabel}
            style={{ transitionTimingFunction: SPRING_EASE }}
            className={cn(
              'absolute bottom-2 right-2 z-20 flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full transition-all duration-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#f4f4f4]/40 disabled:cursor-not-allowed disabled:opacity-40',
              actionMode === 'voice'
                ? 'bg-[#f4f4f4]/10 text-[#f4f4f4] hover:bg-[#f4f4f4]/20'
                : 'bg-[#f4f4f4] text-[#0b0b0b] hover:bg-white',
            )}
          >
            <span
              style={{ transitionTimingFunction: SPRING_EASE }}
              className={cn(
                'absolute inset-0 flex items-center justify-center transition-all duration-300',
                actionMode === 'send'
                  ? 'rotate-0 scale-100 opacity-100'
                  : 'pointer-events-none -rotate-45 scale-50 opacity-0',
              )}
            >
              <ArrowUpIcon />
            </span>
            <span
              style={{ transitionTimingFunction: SPRING_EASE }}
              className={cn(
                'absolute inset-0 flex items-center justify-center transition-all duration-300',
                actionMode === 'stop-streaming' || actionMode === 'stop-recording'
                  ? 'rotate-0 scale-100 opacity-100'
                  : 'pointer-events-none rotate-45 scale-50 opacity-0',
              )}
            >
              <StopIcon />
            </span>
            <span
              style={{ transitionTimingFunction: SPRING_EASE }}
              className={cn(
                'absolute inset-0 flex items-center justify-center transition-all duration-300',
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

      {galleryState ? (
        <AttachmentGalleryModal
          attachments={attachments}
          galleryState={galleryState}
          onSelectIndex={(index) => setGalleryState((prev) => (prev ? { ...prev, index } : null))}
          onClose={() => setGalleryState(null)}
        />
      ) : null}
    </div>
  );
});

PromptInput.displayName = 'PromptInput';
