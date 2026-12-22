'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  PromptInput,
  type EffortLevel as PromptEffortLabel,
  type ModelName,
  type PromptSubmitData,
  apiValueToEffortLabel,
  effortLabelToApiValue,
  modelLabelToProfileId,
  profileIdToModelLabel,
} from '@/components/ui/ai-chat-input';
import { GlyphMoundVoiceInput } from '@/components/ui/glyph-mound-voice-input';
import { useIngest } from '@/hooks/useIngest';
import { DEFAULT_CHAT_CAPABILITIES, transcribeAudio, updateUserPreferences } from '@/lib/apiClient';
import { parseComposerCommand } from '@/lib/commands';
import type { ChatCapabilitiesDTO, EffortLevel, ModelProfileId } from '@/lib/dtos';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

export interface ChatComposerSubmitPayload {
  text: string;
  modelProfile: ModelProfileId;
  effort: EffortLevel;
  attachments: File[];
  allowGeneralKnowledge?: boolean;
}

export interface ChatComposerProps {
  onSubmit?: (payload: ChatComposerSubmitPayload) => boolean | void | Promise<boolean | void>;
  onEnterUploadEntry?: () => void;
  onAttachmentsChange?: (files: File[]) => void;
  isUploadEntry?: boolean;
  capabilities?: ChatCapabilitiesDTO;
  isStreaming?: boolean;
  onStopGeneration?: () => void;
  className?: string;
  autoFocus?: boolean;
}

export function ChatComposer({
  onSubmit,
  onEnterUploadEntry,
  onAttachmentsChange,
  isUploadEntry = false,
  capabilities = DEFAULT_CHAT_CAPABILITIES,
  isStreaming = false,
  onStopGeneration,
  className = '',
  autoFocus = false,
}: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const [isVoiceActive, setIsVoiceActive] = useState(false);
  const [allowGeneralKnowledge, setAllowGeneralKnowledge] = useState(false);

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const userId = useAuthStore((s) => s.userId);
  const preferredModelProfile = useAuthStore((s) => s.preferredModelProfile);
  const preferredEffortEveryday = useAuthStore((s) => s.preferredEffortEveryday);
  const preferredEffortReasoning = useAuthStore((s) => s.preferredEffortReasoning);

  const modelProfile = useUIStore((s) => s.modelProfile);
  const effort = useUIStore((s) => s.effort);
  const isThinkModeActive = useUIStore((s) => s.isThinkModeActive);
  const setModelProfile = useUIStore((s) => s.setModelProfile);
  const setEffort = useUIStore((s) => s.setEffort);
  const hydrateModelPreferences = useUIStore((s) => s.hydrateModelPreferences);

  const hydratedPrefSignatureRef = useRef<string | null>(null);
  useEffect(() => {
    if (!isAuthenticated || !userId) {
      hydratedPrefSignatureRef.current = null;
      return;
    }
    const signature = `${userId}:${preferredModelProfile}:${preferredEffortEveryday}:${preferredEffortReasoning}`;
    if (hydratedPrefSignatureRef.current === signature) {
      return;
    }
    hydratedPrefSignatureRef.current = signature;
    hydrateModelPreferences({
      modelProfile: preferredModelProfile,
      effortEveryday: preferredEffortEveryday,
      effortReasoning: preferredEffortReasoning,
    });
  }, [
    hydrateModelPreferences,
    isAuthenticated,
    preferredEffortEveryday,
    preferredEffortReasoning,
    preferredModelProfile,
    userId,
  ]);

  const { submitIngest } = useIngest({ autoHydrate: false });

  const effectiveModelProfile: ModelProfileId = useMemo(() => {
    const matched = capabilities.models.find((m) => m.id === modelProfile);
    if (matched && !matched.enabled) {
      const enabledFallback = capabilities.models.find((m) => m.enabled);
      return enabledFallback?.id ?? modelProfile;
    }
    return modelProfile;
  }, [capabilities.models, modelProfile]);

  const effectiveEffort: EffortLevel = isThinkModeActive ? 'high' : effort;
  const activeModelCapability = useMemo(
    () => capabilities.models.find((m) => m.id === effectiveModelProfile),
    [capabilities.models, effectiveModelProfile],
  );

  const handleModelChange = useCallback(
    (nextModelLabel: ModelName) => {
      const nextProfile = modelLabelToProfileId(nextModelLabel);
      setModelProfile(nextProfile);
      if (isAuthenticated) {
        const nextState = useUIStore.getState();
        void updateUserPreferences({
          preferred_model_profile: nextProfile,
          preferred_effort_everyday: nextState.effortByProfile.everyday,
          preferred_effort_reasoning: nextState.effortByProfile.reasoning,
        }).catch(() => {
          // Non-blocking preference sync
        });
      }
    },
    [isAuthenticated, setModelProfile],
  );

  const handleEffortChange = useCallback(
    (nextEffortLabel: PromptEffortLabel) => {
      const nextEffort = effortLabelToApiValue(nextEffortLabel);
      setEffort(nextEffort);
      if (isAuthenticated) {
        const nextState = useUIStore.getState();
        void updateUserPreferences({
          preferred_model_profile: nextState.modelProfile,
          preferred_effort_everyday: nextState.effortByProfile.everyday,
          preferred_effort_reasoning: nextState.effortByProfile.reasoning,
        }).catch(() => {
          // Non-blocking preference sync
        });
      }
    },
    [isAuthenticated, setEffort],
  );

  const handlePromptSubmit = useCallback(
    async (data: PromptSubmitData): Promise<boolean> => {
      const parsed = parseComposerCommand(data.text);

      if (parsed.kind === 'unknown_command') {
        toast.info(parsed.helpText);
        return false;
      }

      const isIncognitoMode = useUIStore.getState().isIncognitoMode;
      const conversationId = useChatStore.getState().conversationId;

      if (parsed.kind === 'upload') {
        if (!parsed.text && data.attachments.length === 0) {
          onEnterUploadEntry?.();
          setQuery('');
          return true;
        }

        try {
          await submitIngest({
            text: parsed.text || undefined,
            files: data.attachments.length > 0 ? data.attachments : undefined,
            conversationId: !isIncognitoMode ? conversationId : undefined,
            chatOrigin: !isIncognitoMode,
          });
          setQuery('');
          return true;
        } catch {
          // Preserve draft text and attachments so the user can retry.
          return false;
        }
      }

      if (data.attachments.length > 0 || (isUploadEntry && parsed.text)) {
        try {
          await submitIngest({
            text: parsed.text || undefined,
            files: data.attachments.length > 0 ? data.attachments : undefined,
            conversationId: !isIncognitoMode ? conversationId : undefined,
            chatOrigin: !isIncognitoMode,
          });
          setQuery('');
          return true;
        } catch {
          // Preserve draft text and files when submission fails.
          return false;
        }
      }

      if (!parsed.text) {
        return false;
      }

      const useGeneralForThisMessage = allowGeneralKnowledge;
      const result = await Promise.resolve(
        onSubmit?.({
          text: parsed.text,
          modelProfile: data.modelProfile,
          effort: data.effortValue,
          attachments: data.attachments,
          ...(useGeneralForThisMessage ? { allowGeneralKnowledge: true } : {}),
        }),
      );
      if (result === false) {
        return false;
      }
      setQuery('');
      // Per-message permission never carries over to the next turn.
      setAllowGeneralKnowledge(false);
      return true;
    },
    [allowGeneralKnowledge, isUploadEntry, onEnterUploadEntry, onSubmit, submitIngest],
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

  const maxAttachments = capabilities.upload?.max_files ?? 5;

  return (
    <div className={cn('flex w-full flex-col items-center gap-2', className)}>
      <PromptInput
        value={query}
        onChange={setQuery}
        onSubmit={handlePromptSubmit}
        placeholder={
          isUploadEntry ? 'Drop files or type notes to save to your memory...' : 'Ask anything...'
        }
        autoFocus={autoFocus}
        maxAttachments={maxAttachments}
        model={profileIdToModelLabel(effectiveModelProfile)}
        onModelChange={handleModelChange}
        availableModels={capabilities.models}
        effort={apiValueToEffortLabel(effectiveEffort)}
        onEffortChange={handleEffortChange}
        supportedEfforts={activeModelCapability?.supported_efforts}
        onAttachmentsChange={onAttachmentsChange}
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
      {!isUploadEntry && (
        <label className="inline-flex items-center gap-2 text-[12px] text-[var(--text-muted)] select-none cursor-pointer">
          <input
            type="checkbox"
            checked={allowGeneralKnowledge}
            onChange={(e) => setAllowGeneralKnowledge(e.target.checked)}
            disabled={isStreaming}
            aria-label="Allow general knowledge for this message if nothing is in my notes"
            className="h-3.5 w-3.5 rounded border border-[var(--border-hairline)] accent-[var(--accent,#6e9ef8)] cursor-pointer"
          />
          <span>Allow general knowledge for this message if not in notes</span>
        </label>
      )}
    </div>
  );
}

export default ChatComposer;
