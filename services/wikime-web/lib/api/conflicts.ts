import { API_ENDPOINTS } from '@/lib/constants';
import type {
  ConflictListResponseDTO,
  ConflictRecordDTO,
  ConflictResolveRequestDTO,
  ConflictResolveResponseDTO,
  DeadReportDTO,
  ResolveDeadReportPayloadDTO,
} from '@/lib/dtos';
import {
  type MutationRequestOptions,
  apiFetch,
  parseApiErrorResponse,
  withIdempotencyHeaders,
} from '@/lib/api/http';

export async function listConflicts(signal?: AbortSignal): Promise<ConflictRecordDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.CONFLICTS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load conflicts.');
  }
  const data = (await response.json()) as ConflictListResponseDTO | ConflictRecordDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  return Array.isArray(data?.conflicts) ? data.conflicts : [];
}

export async function resolveConflict(
  conflictId: string,
  payload: ConflictResolveRequestDTO,
  options?: MutationRequestOptions,
): Promise<ConflictResolveResponseDTO> {
  const response = await apiFetch(API_ENDPOINTS.CONFLICT_RESOLVE(conflictId), {
    method: 'POST',
    headers: withIdempotencyHeaders(
      { 'Content-Type': 'application/json' },
      options?.idempotencyKey,
    ),
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to resolve conflict.');
  }
  return (await response.json()) as ConflictResolveResponseDTO;
}

export async function listDeadReports(signal?: AbortSignal): Promise<DeadReportDTO[]> {
  const response = await apiFetch(API_ENDPOINTS.DEAD_REPORTS, {
    method: 'GET',
    signal,
  });
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load failed ingestions.');
  }
  const data = (await response.json()) as
    { items?: DeadReportDTO[]; reports?: DeadReportDTO[] } | DeadReportDTO[];
  if (Array.isArray(data)) {
    return data;
  }
  if (Array.isArray(data?.items)) {
    return data.items;
  }
  return Array.isArray(data?.reports) ? data.reports : [];
}

export async function resolveDeadReport(
  reportId: string,
  payload: ResolveDeadReportPayloadDTO,
  options?: MutationRequestOptions,
): Promise<unknown> {
  const response = await apiFetch(
    `${API_ENDPOINTS.DEAD_REPORTS}/${encodeURIComponent(reportId)}/resolve`,
    {
      method: 'POST',
      headers: withIdempotencyHeaders(
        { 'Content-Type': 'application/json' },
        options?.idempotencyKey,
      ),
      body: JSON.stringify(payload),
      signal: options?.signal,
    },
  );
  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to resolve failed ingestion.');
  }
  return response.json();
}
