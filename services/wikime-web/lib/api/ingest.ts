import { API_ENDPOINTS } from '@/lib/constants';
import type {
  ConfirmIngestPayloadDTO,
  DiscardIngestPayloadDTO,
  DiscardIngestResponseDTO,
  IngestAssertionListResponseDTO,
  IngestBatchSubmitResponseDTO,
  IngestCorrectionPayloadDTO,
  IngestCorrectionResponseDTO,
  IngestDraftDTO,
  IngestListResponseDTO,
  IngestSubmitResponseDTO,
  PatchIngestPayloadDTO,
  UnitDecisionPayloadDTO,
  UnitDecisionResponseDTO,
  UnitListResponseDTO,
} from '@/lib/dtos';
import {
  type MutationRequestOptions,
  apiFetch,
  parseApiErrorResponse,
  withIdempotencyHeaders,
} from '@/lib/api/http';

export async function submitIngest(
  input: {
    text?: string;
    files?: File[];
    conversationId?: string | null;
    chatOrigin?: boolean;
    asJson?: boolean;
  },
  options?: MutationRequestOptions,
): Promise<IngestBatchSubmitResponseDTO> {
  const trimmedText = input.text?.trim() ?? '';
  const hasFiles = (input.files?.length ?? 0) > 0;
  const idempotencyKey = options?.idempotencyKey ?? crypto.randomUUID();

  let response: Response;
  if (input.asJson && !hasFiles) {
    const jsonBody: Record<string, unknown> = {};
    if (trimmedText) jsonBody.text = trimmedText;
    if (input.conversationId) jsonBody.conversation_id = input.conversationId;
    if (input.chatOrigin !== undefined) jsonBody.chat_origin = input.chatOrigin;
    jsonBody.multi_source_batch = true;

    response = await apiFetch(API_ENDPOINTS.INGEST, {
      method: 'POST',
      headers: withIdempotencyHeaders({ 'Content-Type': 'application/json' }, idempotencyKey),
      body: JSON.stringify(jsonBody),
      signal: options?.signal,
    });
  } else {
    const formData = new FormData();
    if (trimmedText) {
      formData.append('text', trimmedText);
    }
    for (const file of input.files ?? []) {
      formData.append('files', file);
    }
    if (input.conversationId) {
      formData.append('conversation_id', input.conversationId);
    }
    if (input.chatOrigin !== undefined) {
      formData.append('chat_origin', input.chatOrigin ? 'true' : 'false');
    }
    formData.append('multi_source_batch', 'true');
    formData.append('allow_partial', 'true');

    response = await apiFetch(API_ENDPOINTS.INGEST, {
      method: 'POST',
      headers: withIdempotencyHeaders(undefined, idempotencyKey),
      body: formData,
      signal: options?.signal,
    });
  }

  if (!response.ok || response.status !== 202) {
    throw await parseApiErrorResponse(response, `Upload failed with status ${response.status}.`);
  }

  const payload = (await response.json()) as IngestBatchSubmitResponseDTO | IngestSubmitResponseDTO;
  if ('items' in payload) {
    if (!Array.isArray(payload.items)) {
      throw new Error('Upload returned an invalid batch response.');
    }
    return payload;
  }
  return {
    batch_id: payload.batch_id ?? null,
    items: [payload],
    rejected_files: payload.rejected_files ?? [],
  };
}

export async function listIngests(
  status: 'active' | 'failed' | 'all' = 'active',
  opts?: AbortSignal | { signal?: AbortSignal; conversationId?: string | null },
): Promise<IngestDraftDTO[]> {
  const signal = opts && 'aborted' in opts ? opts : opts?.signal;
  const conversationId = opts && !('aborted' in opts) ? opts.conversationId : undefined;
  const qs = new URLSearchParams({ status });
  if (conversationId) {
    qs.set('conversation_id', conversationId);
  }
  const url = `${API_ENDPOINTS.INGEST}?${qs.toString()}`;
  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load pending uploads.');
  }
  const data = (await response.json()) as IngestListResponseDTO | IngestDraftDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  return Array.isArray(data?.items) ? data.items : [];
}

export async function getIngest(ingestId: string, signal?: AbortSignal): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DETAIL(ingestId), {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to fetch upload status.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function listIngestAssertions(
  ingestId: string,
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<IngestAssertionListResponseDTO> {
  const qs = new URLSearchParams();
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const baseUrl = API_ENDPOINTS.INGEST_ASSERTIONS(ingestId);
  const url = query ? `${baseUrl}?${query}` : baseUrl;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load extracted assertions.');
  }
  return (await response.json()) as IngestAssertionListResponseDTO;
}

export async function listIngestUnits(
  ingestId: string,
  params?: { publication_state?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<UnitListResponseDTO> {
  const qs = new URLSearchParams();
  if (params?.publication_state) qs.set('publication_state', params.publication_state);
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const baseUrl = `${API_ENDPOINTS.INGEST_DETAIL(ingestId)}/units`;
  const url = query ? `${baseUrl}?${query}` : baseUrl;

  const response = await apiFetch(url, { method: 'GET', signal });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load extracted knowledge units.');
  }
  return (await response.json()) as UnitListResponseDTO;
}

export async function decideIngestUnit(
  ingestId: string,
  unitId: string,
  payload: UnitDecisionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<UnitDecisionResponseDTO> {
  const url = `${API_ENDPOINTS.INGEST_DETAIL(ingestId)}/units/${encodeURIComponent(unitId)}/decision`;
  const response = await apiFetch(url, {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to save review decision.');
  }
  return (await response.json()) as UnitDecisionResponseDTO;
}

export async function submitIngestCorrection(
  ingestId: string,
  payload: IngestCorrectionPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestCorrectionResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_CORRECTIONS(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to submit factual correction.');
  }
  return (await response.json()) as IngestCorrectionResponseDTO;
}

export async function patchIngest(
  ingestId: string,
  payload: PatchIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DETAIL(ingestId), {
    method: 'PATCH',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to update draft metadata.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function confirmIngest(
  ingestId: string,
  payload: ConfirmIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_CONFIRM(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to confirm and index draft.');
  }
  return (await response.json()) as IngestDraftDTO;
}

export async function discardIngest(
  ingestId: string,
  payload?: DiscardIngestPayloadDTO,
  options?: MutationRequestOptions,
): Promise<DiscardIngestResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_DISCARD(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload ?? {}),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to discard draft.');
  }
  return (await response.json()) as DiscardIngestResponseDTO;
}

export async function retryIngest(
  ingestId: string,
  options?: MutationRequestOptions,
): Promise<IngestDraftDTO> {
  const response = await apiFetch(API_ENDPOINTS.INGEST_RETRY(ingestId), {
    method: 'POST',
    headers: withIdempotencyHeaders(undefined, options?.idempotencyKey),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to retry upload.');
  }
  return (await response.json()) as IngestDraftDTO;
}
