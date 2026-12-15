'use client';

import React, { useCallback, useState } from 'react';
import { toast } from 'sonner';
import { PromptInput, type PromptSubmitData } from '@/components/ui/ai-chat-input';
import { GlyphMoundVoiceInput } from '@/components/ui/glyph-mound-voice-input';
import { useIngest } from '@/hooks/useIngest';
import { transcribeAudio } from '@/lib/apiClient';
import { parseComposerCommand } from '@/lib/commands';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  isStreaming?: boolean;
  onStopGeneration?: () => void;
  className?: string;
  autoFocus?: boolean;
}

export function ChatComposer({
  onSubmit,
  isStreaming = false,
  onStopGeneration,
  className = '',
  autoFocus = false,
}: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const [isVoiceActive, setIsVoiceActive] = useState(false);

  const { submitIngest } = useIngest({ autoHydrate: false });

  const handlePromptSubmit = useCallback(
    async (data: PromptSubmitData): Promise<boolean> => {
      const parsed = parseComposerCommand(data.text);

      if (parsed.kind === 'unknown_command') {
        toast.info(parsed.helpText);
        return false;
      }

      if (parsed.kind === 'upload') {
        if (data.attachments.length > 0) {
          toast.info(
            'Use Quick Capture or /triage for file uploads; attachments were kept in your composer.',
          );
          return false;
        }

        if (!parsed.text) {
          useUIStore.getState().setQuickCaptureOpen(true);
          setQuery('');
          return true;
        }

        try {
          await submitIngest({ text: parsed.text });
          setQuery('');
          return true;
        } catch {
          // Preserve draft text so the user can retry.
          return false;
        }
      }

      if (data.attachments.length > 0) {
        toast.info(
          'Image attachments are not supported in chat requests yet and were kept in your composer.',
        );
        return false;
      }

      if (!parsed.text) {
        return false;
      }

      onSubmit?.(parsed.text);
      setQuery('');
      return true;
    },
    [onSubmit, submitIngest],
  );

  const handleVoiceTranscript = useCallback((transcript: string) => {
    const trimmed = transcript.trim();
    if (trimmed) {
      setQuery((prev) => (prev.trim() ? `${prev.trim()} ${trimmed}` : trimmed));
    }
    setIsVoiceActive(false);
  }, []);

  const handleAudioCapture = useCallback(
    (blob: Blob) => transcribeAudio(blob).then((response) => response.text),
    [],
  );

  const handleVoiceError = useCallback((message: string) => {
    toast.error(message);
  }, []);

  return (
    <div className={cn('flex w-full justify-center', className)}>
      <PromptInput
        value={query}
        onChange={setQuery}
        onSubmit={handlePromptSubmit}
        placeholder="Ask anything..."
        autoFocus={autoFocus}
        isStreaming={isStreaming}
        onStopGeneration={onStopGeneration}
        isVoiceActive={isVoiceActive}
        onVoiceToggle={() => setIsVoiceActive((prev) => !prev)}
        voiceOverlay={
          <GlyphMoundVoiceInput
            embedded
            autoStart
            liveMode
            variant="glyph"
            className="border-0"
            onCancel={() => setIsVoiceActive(false)}
            onTranscript={handleVoiceTranscript}
            onAudioCapture={handleAudioCapture}
            onError={handleVoiceError}
          />
        }
      />
    </div>
  );
}

export default ChatComposer;
