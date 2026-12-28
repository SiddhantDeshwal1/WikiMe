import { API_ENDPOINTS } from '@/lib/constants';
import type { TokenUsageResponseDTO } from '@/lib/dtos';
import { apiFetch, parseApiErrorResponse } from '@/lib/api/http';

export async function fetchTokenUsage(
  days: number = 365,
  signal?: AbortSignal,
): Promise<TokenUsageResponseDTO> {
  const response = await apiFetch(
    `${API_ENDPOINTS.USAGE_TOKENS}?days=${encodeURIComponent(String(days))}`,
    {
      method: 'GET',
      signal,
    },
  );

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to load token usage.');
  }

  return (await response.json()) as TokenUsageResponseDTO;
}
