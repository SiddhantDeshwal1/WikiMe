'use client';

import React, { useCallback, useState } from 'react';
import { PromptInput, type PromptSubmitData } from '@/components/ui/ai-chat-input';
import { GlyphMoundVoiceInput } from '@/components/ui/glyph-mound-voice-input';
import { useIngest } from '@/hooks/useIngest';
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

  const composerMode = useUIStore((s) => s.composerMode);
  const { submitIngest } = useIngest({ autoHydrate: false });

  const isUploadMode = composerMode === 'upload' || (composerMode as string) === 'capture';

  const handlePromptSubmit = useCallback(
    (data: PromptSubmitData) => {
      const trimmed = data.text.trim();
      if (!trimmed && data.attachments.length === 0) return;

      if (isUploadMode && trimmed) {
        void submitIngest({ text: trimmed })
          .then(() => {
            setQuery('');
          })
          .catch(() => {
            // Preserve draft text so the user can retry.
          });
        return;
      }

      if (!trimmed) return;
      onSubmit?.(trimmed);
      setQuery('');
    },
    [isUploadMode, onSubmit, submitIngest],
  );

  const handleVoiceTranscript = useCallback((transcript: string) => {
    const trimmed = transcript.trim();
    if (trimmed) {
      setQuery((prev) => (prev.trim() ? `${prev.trim()} ${trimmed}` : trimmed));
    }
    setIsVoiceActive(false);
  }, []);

  return (
    <div className={cn('flex w-full justify-center', className)}>
      <PromptInput
        value={query}
        onChange={setQuery}
        onSubmit={handlePromptSubmit}
        placeholder={isUploadMode ? 'Save a note or thought...' : 'Ask anything...'}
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
          />
        }
      />
    </div>
  );
}

export default ChatComposer;
