'use client';

import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Plus, Mic, ArrowUp, Maximize2, Minimize2, X, ImagePlus, Zap } from 'lucide-react';
import { toast } from 'sonner';
import { useUIStore } from '@/stores/uiStore';
import { useQuickCapture } from '@/hooks/useQuickCapture';
import { ThinkMenu } from '@/components/chat/ThinkMenu';
import { cn } from '@/lib/utils';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  className?: string;
  autoFocus?: boolean;
}

interface Attachment {
  url: string;
  name: string;
}

interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onend: (() => void) | null;
  onerror: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getSpeechRecognition(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

const LINE_HEIGHT_PX = 24;
const iconButton =
  'w-9 h-9 rounded-full flex items-center justify-center shrink-0 cursor-pointer text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] hover:bg-[var(--gx-pill)] transition-[color,background-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

export function ChatComposer({ onSubmit, className = '', autoFocus = false }: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const [attachment, setAttachment] = useState<Attachment | null>(null);
  const [hasWrapped, setHasWrapped] = useState(false);
  const [userExpanded, setUserExpanded] = useState(false);
  const [isListening, setIsListening] = useState(false);
  const [canDictate, setCanDictate] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);

  const composerMode = useUIStore((s) => s.composerMode);
  const setQuickCaptureOpen = useUIStore((s) => s.setQuickCaptureOpen);
  const { capture } = useQuickCapture();

  const isCapture = composerMode === 'capture';
  const hasQuery = query.trim().length > 0;
  const isExpanded = userExpanded || attachment !== null || hasWrapped;

  useEffect(() => {
    setCanDictate(getSpeechRecognition() !== null);
  }, []);

  // Auto-grow the textarea and detect when the text no longer fits on one line (hysteresis:
  // once expanded because of wrapping it stays a card until the draft is cleared).
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const next = Math.min(el.scrollHeight, 240);
    el.style.height = `${Math.max(next, LINE_HEIGHT_PX)}px`;
    if (query.length === 0) {
      setHasWrapped(false);
    } else if (query.includes('\n') || el.scrollHeight > LINE_HEIGHT_PX + 4) {
      setHasWrapped(true);
    }
  }, [query, isExpanded]);

  useEffect(() => {
    return () => {
      recognitionRef.current?.stop();
      recognitionRef.current = null;
    };
  }, []);

  useEffect(() => {
    return () => {
      if (attachment) URL.revokeObjectURL(attachment.url);
    };
  }, [attachment]);

  const handleFormSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) return;
    if (isCapture) {
      capture(trimmed);
    } else {
      onSubmit?.(trimmed);
    }
    setQuery('');
    setAttachment(null);
    setUserExpanded(false);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleFormSubmit();
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !file.type.startsWith('image/')) return;
    setAttachment({ url: URL.createObjectURL(file), name: file.name });
    toast('Image attached for preview', { description: "Attachments aren't sent yet." });
  };

  const handleRemoveAttachment = () => {
    setAttachment(null);
    textareaRef.current?.focus();
  };

  const handleMicClick = () => {
    if (isListening) {
      recognitionRef.current?.stop();
      return;
    }
    const Ctor = getSpeechRecognition();
    if (!Ctor) return;
    const recognition = new Ctor();
    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.onresult = (event) => {
      const transcript = Array.from(event.results)
        .map((result) => result[0]?.transcript ?? '')
        .join(' ')
        .trim();
      if (transcript) {
        setQuery((prev) => (prev ? `${prev} ${transcript}` : transcript));
      }
    };
    const cleanup = () => {
      recognitionRef.current = null;
      setIsListening(false);
    };
    recognition.onend = cleanup;
    recognition.onerror = cleanup;
    recognitionRef.current = recognition;
    try {
      setIsListening(true);
      recognition.start();
    } catch {
      cleanup();
    }
  };

  const placeholder = isCapture ? 'Paste a link or jot a note' : 'Ask your saved memories';
  const gridTemplateColumns = canDictate ? 'auto 1fr auto auto auto' : 'auto 1fr auto auto';
  const gridTemplateAreas = isExpanded
    ? canDictate
      ? '"thumb thumb thumb thumb expand" "input input input input input" "plus . model mic submit"'
      : '"thumb thumb thumb expand" "input input input input" "plus . model submit"'
    : canDictate
      ? '"plus input model mic submit"'
      : '"plus input model submit"';

  return (
    <form
      onSubmit={handleFormSubmit}
      data-state={isExpanded ? 'expanded' : 'compact'}
      style={{
        minHeight: userExpanded ? 340 : isExpanded ? 210 : 60,
        gridTemplateColumns,
        gridTemplateAreas,
        gridTemplateRows: isExpanded ? 'auto 1fr auto' : 'auto',
      }}
      className={cn(
        'grid w-full max-w-[720px] mx-auto bg-[var(--gx-composer)] border border-[var(--gx-border)] focus-within:border-[var(--gx-pill-border)] transition-[min-height,border-radius,border-color] duration-[220ms] ease-[var(--ease-out)] motion-reduce:transition-none',
        isExpanded
          ? 'rounded-[26px] p-4 gap-x-2 gap-y-3'
          : 'rounded-full px-3 items-center gap-x-1',
        className,
      )}
    >
      {/* Attachment thumbnail (expanded only) */}
      {attachment && (
        <div
          style={{ gridArea: 'thumb' }}
          className="wm-feedback relative w-24 h-24 justify-self-start"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={attachment.url}
            alt={attachment.name}
            className="w-24 h-24 rounded-2xl object-cover border border-[var(--gx-border)]"
          />
          <button
            type="button"
            onClick={handleRemoveAttachment}
            aria-label="Remove attachment"
            className="absolute -top-2 -right-2 w-6 h-6 rounded-full bg-[var(--gx-pill)] border border-[var(--gx-pill-border)] flex items-center justify-center text-[var(--gx-text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            <X className="w-3 h-3" strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>
      )}

      {/* Expand / shrink toggle (expanded only) */}
      {isExpanded && (
        <button
          type="button"
          onClick={() => setUserExpanded((v) => !v)}
          aria-label={userExpanded ? 'Shrink composer' : 'Expand composer'}
          aria-pressed={userExpanded}
          style={{ gridArea: 'expand' }}
          className={cn(iconButton, 'self-start justify-self-end -mt-2 -mr-2')}
        >
          {userExpanded ? (
            <Minimize2 className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          ) : (
            <Maximize2 className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
          )}
        </button>
      )}

      {/* Add / attach menu */}
      <div style={{ gridArea: 'plus' }} className={isExpanded ? 'self-end' : 'self-center'}>
        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild>
            <button type="button" aria-label="Add attachment or tool" className={iconButton}>
              <Plus className="w-5 h-5" strokeWidth={1.5} aria-hidden="true" />
            </button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content
              side="top"
              align="start"
              sideOffset={8}
              className="wm-menu z-50 min-w-[200px] rounded-2xl border border-[var(--gx-border)] bg-[var(--gx-composer)] p-1 text-sm text-[var(--gx-text)] focus:outline-none"
            >
              <DropdownMenu.Item
                onSelect={() => fileInputRef.current?.click()}
                className="flex items-center gap-3 px-3 py-2 rounded-xl cursor-pointer hover:bg-[var(--gx-pill)] focus:bg-[var(--gx-pill)] focus:outline-none"
              >
                <ImagePlus
                  className="w-4 h-4 text-[var(--gx-text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                Attach image
              </DropdownMenu.Item>
              <DropdownMenu.Item
                onSelect={() => setQuickCaptureOpen(true)}
                className="flex items-center gap-3 px-3 py-2 rounded-xl cursor-pointer hover:bg-[var(--gx-pill)] focus:bg-[var(--gx-pill)] focus:outline-none"
              >
                <Zap
                  className="w-4 h-4 text-[var(--gx-text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                Quick capture
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          onChange={handleFileChange}
          className="hidden"
          aria-hidden="true"
          tabIndex={-1}
          data-testid="composer-file-input"
        />
      </div>

      {/* Prompt input */}
      <textarea
        ref={textareaRef}
        rows={1}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={handleKeyDown}
        autoFocus={autoFocus}
        placeholder={placeholder}
        aria-label={placeholder}
        style={{ gridArea: 'input', lineHeight: `${LINE_HEIGHT_PX}px` }}
        className={cn(
          'w-full min-w-0 resize-none bg-transparent border-0 px-2 text-[16px] text-[var(--gx-text)] placeholder:text-[var(--gx-text-meta)] placeholder:whitespace-nowrap placeholder:overflow-hidden placeholder:text-ellipsis font-sans selection:bg-[var(--accent-soft)] focus:outline-none focus:ring-0',
          isExpanded ? 'overflow-y-auto self-start' : 'overflow-hidden self-center',
        )}
      />

      {/* Reasoning mode */}
      <div style={{ gridArea: 'model' }} className={isExpanded ? 'self-end' : 'self-center'}>
        <ThinkMenu />
      </div>

      {/* Dictation */}
      {canDictate && (
        <div style={{ gridArea: 'mic' }} className={isExpanded ? 'self-end' : 'self-center'}>
          <button
            type="button"
            onClick={handleMicClick}
            aria-label={isListening ? 'Stop dictation' : 'Start dictation'}
            aria-pressed={isListening}
            className={cn(iconButton, isListening && 'text-[var(--gx-text)] bg-[var(--gx-pill)]')}
          >
            <Mic className="w-[18px] h-[18px]" strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>
      )}

      {/* Submit */}
      <div style={{ gridArea: 'submit' }} className={isExpanded ? 'self-end' : 'self-center'}>
        <button
          type="submit"
          disabled={!hasQuery}
          aria-label={isCapture ? 'Save capture' : 'Send message'}
          className="w-9 h-9 rounded-full inline-flex items-center justify-center bg-[var(--gx-submit)] hover:bg-[var(--gx-submit-hover)] text-white disabled:bg-[var(--gx-pill)] disabled:text-[var(--gx-text-meta)] disabled:cursor-not-allowed cursor-pointer transition-[background-color,color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <ArrowUp className="w-5 h-5" strokeWidth={2} aria-hidden="true" />
        </button>
      </div>
    </form>
  );
}

export default ChatComposer;
