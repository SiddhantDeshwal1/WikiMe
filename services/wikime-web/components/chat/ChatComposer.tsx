'use client';

import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import {
  Plus,
  Mic,
  ArrowUp,
  Maximize2,
  Minimize2,
  X,
  Paperclip,
  Zap,
  Square,
  FileText,
  AlertCircle,
} from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { useIngest } from '@/hooks/useIngest';
import { ThinkMenu } from '@/components/chat/ThinkMenu';
import { INGEST_LIMITS } from '@/lib/constants';
import { formatFileSize, parseComposerCommand, validateIngestFiles } from '@/lib/commands';
import { cn } from '@/lib/utils';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  isStreaming?: boolean;
  onStopGeneration?: () => void;
  className?: string;
  autoFocus?: boolean;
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

export function ChatComposer({
  onSubmit,
  isStreaming = false,
  onStopGeneration,
  className = '',
  autoFocus = false,
}: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [inlineNotice, setInlineNotice] = useState<string | null>(null);
  const [hasWrapped, setHasWrapped] = useState(false);
  const [userExpanded, setUserExpanded] = useState(false);
  const [isListening, setIsListening] = useState(false);
  const [canDictate, setCanDictate] = useState(false);
  const [isUploadSubmitting, setIsUploadSubmitting] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);

  const composerMode = useUIStore((s) => s.composerMode);
  const setComposerMode = useUIStore((s) => s.setComposerMode);
  const setQuickCaptureOpen = useUIStore((s) => s.setQuickCaptureOpen);
  const { submitIngest } = useIngest({ autoHydrate: false });

  const isUploadMode = composerMode === 'upload' || (composerMode as string) === 'capture';
  const hasQuery = query.trim().length > 0;
  const hasFiles = files.length > 0;
  const canSubmit = (hasQuery || hasFiles) && !isUploadSubmitting;
  const isExpanded = userExpanded || hasFiles || hasWrapped || inlineNotice !== null;

  useEffect(() => {
    setCanDictate(getSpeechRecognition() !== null);
  }, []);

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

  const performUpload = async (uploadText: string, uploadFiles: File[]) => {
    const validation = validateIngestFiles(uploadFiles);
    if (validation.error) {
      setInlineNotice(validation.error);
      return;
    }
    if (!uploadText.trim() && uploadFiles.length === 0) {
      return;
    }

    setIsUploadSubmitting(true);
    setInlineNotice(null);
    try {
      await submitIngest({
        text: uploadText.trim() || undefined,
        files: uploadFiles,
      });
      // Clear draft ONLY after 202 Accepted
      setQuery('');
      setFiles([]);
      setUserExpanded(false);
      setInlineNotice(null);
    } catch (err) {
      // Retain draft (text + files) so the user can fix or retry
      const message = err instanceof Error ? err.message : 'Upload failed. Please try again.';
      setInlineNotice(message);
    } finally {
      setIsUploadSubmitting(false);
    }
  };

  const handleFormSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (isUploadSubmitting) return;

    const parsed = parseComposerCommand(query);

    if (parsed.kind === 'unknown_command') {
      setInlineNotice(`Unknown command "${parsed.command}". ${parsed.helpText}`);
      return;
    }

    if (parsed.kind === 'upload') {
      if (!parsed.text && files.length === 0) {
        setComposerMode('upload');
        setQuery('');
        setInlineNotice(null);
        textareaRef.current?.focus();
        return;
      }
      await performUpload(parsed.text, files);
      return;
    }

    if (isUploadMode || files.length > 0) {
      if (!parsed.text && files.length === 0) return;
      await performUpload(parsed.text, files);
      return;
    }

    if (!parsed.text) return;
    setInlineNotice(null);
    onSubmit?.(parsed.text);
    setQuery('');
    setUserExpanded(false);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void handleFormSubmit();
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const selected = Array.from(e.target.files ?? []);
    e.target.value = '';
    if (selected.length === 0) return;

    const { accepted, error } = validateIngestFiles(selected, files);
    if (error) {
      setInlineNotice(error);
      return;
    }
    setInlineNotice(null);
    setFiles(accepted);
  };

  const handleRemoveFile = (index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
    setInlineNotice(null);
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

  const parsedPreview = parseComposerCommand(query);
  const willUpload = isUploadMode || hasFiles || parsedPreview.kind === 'upload';
  const placeholder = isUploadMode
    ? 'Paste a link, jot a note, or attach files (.txt, .md, .pdf, .docx)'
    : 'Ask your saved memories (or type /upload)';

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
      onSubmit={(e) => {
        void handleFormSubmit(e);
      }}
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
      {/* Attached files & inline notices (expanded only) */}
      {(hasFiles || inlineNotice) && (
        <div style={{ gridArea: 'thumb' }} className="flex flex-col gap-2 w-full min-w-0">
          {hasFiles && (
            <div className="flex flex-wrap gap-2" aria-label="Attached files">
              {files.map((file, idx) => (
                <div
                  key={`${file.name}-${file.size}-${file.lastModified}-${idx}`}
                  className="inline-flex items-center gap-2 rounded-xl border border-[var(--gx-border)] bg-[var(--gx-pill)] px-3 py-1.5 text-xs text-[var(--gx-text)] max-w-full"
                >
                  <FileText
                    className="w-3.5 h-3.5 shrink-0 text-[var(--gx-text-muted)]"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  />
                  <span className="truncate max-w-[180px] font-medium">{file.name}</span>
                  <span className="text-[var(--gx-text-muted)] font-mono shrink-0">
                    {formatFileSize(file.size)}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleRemoveFile(idx)}
                    aria-label={`Remove ${file.name}`}
                    className="ml-0.5 w-4 h-4 rounded-full inline-flex items-center justify-center text-[var(--gx-text-muted)] hover:text-[var(--gx-text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                  >
                    <X className="w-3 h-3" strokeWidth={1.5} aria-hidden="true" />
                  </button>
                </div>
              ))}
            </div>
          )}

          {inlineNotice && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-xl border border-[var(--semantic-negative,rgba(229,72,77,0.4))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.1))] px-3 py-2 text-xs text-[var(--semantic-negative-text,#ff8a8d)]"
            >
              <AlertCircle
                className="w-4 h-4 shrink-0 mt-0.5"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span className="flex-1">{inlineNotice}</span>
              <button
                type="button"
                onClick={() => setInlineNotice(null)}
                aria-label="Dismiss notice"
                className="shrink-0 text-current opacity-80 hover:opacity-100 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" strokeWidth={1.5} aria-hidden="true" />
              </button>
            </div>
          )}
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
              className="wm-menu z-50 min-w-[230px] rounded-2xl border border-[var(--gx-border)] bg-[var(--gx-composer)] p-1 text-sm text-[var(--gx-text)] focus:outline-none"
            >
              <DropdownMenu.Item
                onSelect={() => fileInputRef.current?.click()}
                className="flex items-center gap-3 px-3 py-2 rounded-xl cursor-pointer hover:bg-[var(--gx-pill)] focus:bg-[var(--gx-pill)] focus:outline-none"
              >
                <Paperclip
                  className="w-4 h-4 text-[var(--gx-text-muted)]"
                  strokeWidth={1.5}
                  aria-hidden="true"
                />
                Attach files (.txt, .md, .pdf, .docx)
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
          multiple
          accept={INGEST_LIMITS.ACCEPT_ATTR}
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
        onChange={(e) => {
          setQuery(e.target.value);
          if (inlineNotice) setInlineNotice(null);
        }}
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

      {/* Submit or Stop Streaming */}
      <div style={{ gridArea: 'submit' }} className={isExpanded ? 'self-end' : 'self-center'}>
        {isStreaming && onStopGeneration ? (
          <button
            type="button"
            onClick={onStopGeneration}
            aria-label="Stop generation"
            className="w-9 h-9 rounded-full inline-flex items-center justify-center bg-[var(--gx-pill)] hover:bg-[var(--gx-pill-border)] text-[var(--gx-text)] cursor-pointer transition-[background-color,color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            <Square className="w-4 h-4 fill-current" strokeWidth={1.5} aria-hidden="true" />
          </button>
        ) : (
          <button
            type="submit"
            disabled={!canSubmit}
            aria-label={willUpload ? 'Upload to knowledge base' : 'Send message'}
            className="w-9 h-9 rounded-full inline-flex items-center justify-center bg-[var(--gx-submit)] hover:bg-[var(--gx-submit-hover)] text-white disabled:bg-[var(--gx-pill)] disabled:text-[var(--gx-text-meta)] disabled:cursor-not-allowed cursor-pointer transition-[background-color,color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
          >
            <ArrowUp className="w-5 h-5" strokeWidth={2} aria-hidden="true" />
          </button>
        )}
      </div>
    </form>
  );
}

export default ChatComposer;
