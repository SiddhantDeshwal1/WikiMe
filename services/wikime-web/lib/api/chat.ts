import { API_ENDPOINTS, INGEST_LIMITS, MODEL_PROFILES } from '@/lib/constants';
import type {
  ChatCapabilitiesDTO,
  ConversationDTO,
  ConversationDetailDTO,
  EffortLevel,
  ModelProfileId,
} from '@/lib/dtos';
import {
  type MutationRequestOptions,
  apiFetch,
  parseApiErrorResponse,
  withIdempotencyHeaders,
} from '@/lib/api/http';

export const DEFAULT_CHAT_CAPABILITIES: ChatCapabilitiesDTO = {
  models: [
    {
      id: 'everyday',
      label: MODEL_PROFILES.everyday.label,
      enabled: true,
      default_effort: 'low',
      supported_efforts: ['low', 'medium', 'high'],
    },
    {
      id: 'reasoning',
      label: MODEL_PROFILES.reasoning.label,
      enabled: true,
      default_effort: 'high',
      supported_efforts: ['low', 'medium', 'high'],
    },
  ],
  default_model_profile: 'everyday',
  default_effort: 'low',
  upload: {
    max_files: INGEST_LIMITS.MAX_FILES,
    max_file_bytes: INGEST_LIMITS.MAX_FILE_BYTES,
    max_total_bytes: INGEST_LIMITS.MAX_TOTAL_BYTES,
    accepted_extensions: [...INGEST_LIMITS.ACCEPTED_EXTENSIONS],
    accepted_filenames: [...INGEST_LIMITS.ACCEPTED_FILENAMES],
  },
};

export async function getChatCapabilities(signal?: AbortSignal): Promise<ChatCapabilitiesDTO> {
  try {
    const response = await apiFetch(API_ENDPOINTS.CHAT_CAPABILITIES, {
      method: 'GET',
      signal,
    });
    if (!response || !response.ok) {
      return DEFAULT_CHAT_CAPABILITIES;
    }
    const raw = (await response.json()) as Partial<ChatCapabilitiesDTO> | null;
    if (!raw || typeof raw !== 'object') {
      return DEFAULT_CHAT_CAPABILITIES;
    }
    const rawModels = Array.isArray(raw.models) ? raw.models : [];
    const normalizedModels = DEFAULT_CHAT_CAPABILITIES.models.map((fallback) => {
      const matched = rawModels.find((m) => m && m.id === fallback.id);
      if (!matched) return fallback;
      const supported = Array.isArray(matched.supported_efforts)
        ? matched.supported_efforts.filter(
            (e): e is EffortLevel => e === 'low' || e === 'medium' || e === 'high',
          )
        : fallback.supported_efforts;
      return {
        id: fallback.id,
        label:
          typeof matched.label === 'string' && matched.label.trim()
            ? matched.label.trim()
            : fallback.label,
        enabled: typeof matched.enabled === 'boolean' ? matched.enabled : fallback.enabled,
        default_effort:
          matched.default_effort === 'low' ||
          matched.default_effort === 'medium' ||
          matched.default_effort === 'high'
            ? matched.default_effort
            : fallback.default_effort,
        supported_efforts: supported.length > 0 ? supported : fallback.supported_efforts,
        unavailable_reason: matched.unavailable_reason ?? null,
      };
    });
    const defaultProfile: ModelProfileId =
      raw.default_model_profile === 'reasoning' ? 'reasoning' : 'everyday';
    const defaultEffort: EffortLevel =
      raw.default_effort === 'low' ||
      raw.default_effort === 'medium' ||
      raw.default_effort === 'high'
        ? raw.default_effort
        : 'low';
    return {
      models: normalizedModels,
      default_model_profile: defaultProfile,
      default_effort: defaultEffort,
      upload: {
        max_files:
          typeof raw.upload?.max_files === 'number'
            ? raw.upload.max_files
            : DEFAULT_CHAT_CAPABILITIES.upload.max_files,
        max_file_bytes:
          typeof raw.upload?.max_file_bytes === 'number'
            ? raw.upload.max_file_bytes
            : DEFAULT_CHAT_CAPABILITIES.upload.max_file_bytes,
        max_total_bytes:
          typeof raw.upload?.max_total_bytes === 'number'
            ? raw.upload.max_total_bytes
            : DEFAULT_CHAT_CAPABILITIES.upload.max_total_bytes,
        accepted_extensions: Array.isArray(raw.upload?.accepted_extensions)
          ? raw.upload.accepted_extensions
          : DEFAULT_CHAT_CAPABILITIES.upload.accepted_extensions,
        accepted_filenames: Array.isArray(raw.upload?.accepted_filenames)
          ? raw.upload.accepted_filenames
          : DEFAULT_CHAT_CAPABILITIES.upload.accepted_filenames,
      },
    };
  } catch {
    return DEFAULT_CHAT_CAPABILITIES;
  }
}

export async function listConversations(signal?: AbortSignal): Promise<ConversationDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATIONS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conversations.');
  }
  const data = (await response.json()) as
    { items?: ConversationDTO[]; conversations?: ConversationDTO[] } | ConversationDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  if (Array.isArray(data?.items)) {
    return data.items;
  }
  return Array.isArray(data?.conversations) ? data.conversations : [];
}

export async function getConversation(
  conversationId: string,
  signal?: AbortSignal,
): Promise<ConversationDetailDTO> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATION_DETAIL(conversationId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conversation.');
  }
  return (await response.json()) as ConversationDetailDTO;
}

export async function deleteConversation(
  conversationId: string,
  options?: MutationRequestOptions,
): Promise<{ id?: string; status?: string }> {
  const response = await apiFetch(API_ENDPOINTS.CONVERSATION_DETAIL(conversationId), {
    method: 'DELETE',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to delete conversation.');
  }
  return (await response.json()) as { id?: string; status?: string };
}
