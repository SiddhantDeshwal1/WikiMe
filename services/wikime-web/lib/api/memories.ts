import { API_ENDPOINTS } from '@/lib/constants';
import type {
  DeleteMemoryResponseDTO,
  EvidenceInspectionDTO,
  MemoryCorrectionPayloadDTO,
  MemoryCorrectionResponseDTO,
  MemoryDetailDTO,
  MemoryListResponseDTO,
  SearchResponseDTO,
} from '@/lib/dtos';
import {
  type MutationRequestOptions,
  apiFetch,
  parseApiErrorResponse,
  withIdempotencyHeaders,
} from '@/lib/api/http';

export async function listMemories(
  params?: { q?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<MemoryListResponseDTO> {
  const qs = new URLSearchParams();
  if (params?.q) qs.set('q', params.q);
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const url = query ? `${API_ENDPOINTS.MEMORIES}?${query}` : API_ENDPOINTS.MEMORIES;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load saved memories.');
  }
  return (await response.json()) as MemoryListResponseDTO;
}

export async function getMemory(itemId: string, signal?: AbortSignal): Promise<MemoryDetailDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_DETAIL(itemId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load memory details.');
  }
  return (await response.json()) as MemoryDetailDTO;
}

export async function getMemoryEvidence(
  itemId: string,
  evidenceId: string,
  options?: {
    versionId?: string | null;
    sourceRevisionId?: string | null;
    signal?: AbortSignal;
  },
): Promise<EvidenceInspectionDTO> {
  const url = API_ENDPOINTS.MEMORY_EVIDENCE(itemId, evidenceId, {
    versionId: options?.versionId,
    sourceRevisionId: options?.sourceRevisionId,
  });
  const response = await apiFetch(url, {
    method: 'GET',
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(
      response,
      response.status === 404
        ? 'Source evidence is unavailable or deleted.'
        : 'Unable to load source evidence.',
    );
  }
  return (await response.json()) as EvidenceInspectionDTO;
}

export async function deleteMemory(
  itemId: string,
  options?: MutationRequestOptions,
): Promise<DeleteMemoryResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_DETAIL(itemId), {
    method: 'DELETE',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to delete memory.');
  }
  return (await response.json()) as DeleteMemoryResponseDTO;
}

export async function submitMemoryCorrection(
  itemId: string,
  payload: MemoryCorrectionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<MemoryCorrectionResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.MEMORY_CORRECTIONS(itemId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to submit memory correction.');
  }
  return (await response.json()) as MemoryCorrectionResponseDTO;
}

export async function searchKnowledge(
  params: { q: string; category?: 'all' | 'memories' | 'chats'; limit?: number },
  signal?: AbortSignal,
): Promise<SearchResponseDTO> {
  const qs = new URLSearchParams();
  qs.set('q', params.q);
  if (params.category) qs.set('category', params.category);
  if (typeof params.limit === 'number') qs.set('limit', String(params.limit));

  const response = await apiFetch(`${API_ENDPOINTS.SEARCH}?${qs.toString()}`, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Search failed.');
  }
  return (await response.json()) as SearchResponseDTO;
}
