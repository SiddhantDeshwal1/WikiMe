'use client';

import { useCallback, useEffect, useMemo } from 'react';
import { toast } from 'sonner';
import {
  ApiError,
  type MutationRequestOptions,
  confirmIngest as apiConfirmIngest,
  discardIngest as apiDiscardIngest,
  getIngest,
  getRegisteredQueryClient,
  listIngestAssertions as apiListIngestAssertions,
  listIngests,
  patchIngest as apiPatchIngest,
  resolveConflict as apiResolveConflict,
  retryIngest as apiRetryIngest,
  submitIngest as apiSubmitIngest,
  submitIngestCorrection as apiSubmitIngestCorrection,
} from '@/lib/apiClient';
import { INGEST_LIMITS } from '@/lib/constants';
import { toChatRouteId } from '@/lib/ingestDisplay';
import type {
  ConfirmIngestPayloadDTO,
  IngestAssertionListResponseDTO,
  IngestConflictAction,
  IngestCorrectionPayloadDTO,
  IngestCorrectionResponseDTO,
  IngestDraftDTO,
  IngestSubmitResponseDTO,
  PatchIngestPayloadDTO,
} from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import {
  POLLABLE_INGEST_STATUSES,
  registerIngestResetListener,
  useIngestStore,
} from '@/stores/ingestStore';

let pollTimerId: ReturnType<typeof setTimeout> | null = null;
let isPollInFlight = false;
let consecutivePollErrors = 0;
let activeSubscribers = 0;
let hydrationPromise: Promise<IngestDraftDTO[]> | null = null;
let visibilityListenerAttached = false;
const indexedNotifiedIds = new Set<string>();

function clearPollTimer(): void {
  if (pollTimerId !== null) {
    clearTimeout(pollTimerId);
    pollTimerId = null;
  }
}

function isDocumentVisible(): boolean {
  if (typeof document === 'undefined') return true;
  return document.visibilityState === 'visible';
}

function getPollableDrafts(): IngestDraftDTO[] {
  const { drafts } = useIngestStore.getState();
  return Object.values(drafts).filter((draft) => POLLABLE_INGEST_STATUSES.has(draft.status));
}

function invalidateMemoryCaches(): void {
  const client = getRegisteredQueryClient();
  if (client) {
    void client.invalidateQueries({ queryKey: ['memories'] });
    void client.invalidateQueries({ queryKey: ['search'] });
    void client.invalidateQueries({ queryKey: ['conflicts'] });
  }
}

function markIndexedIfNeeded(draft: IngestDraftDTO): void {
  if (draft.status === 'INDEXED' && !indexedNotifiedIds.has(draft.ingest_id)) {
    indexedNotifiedIds.add(draft.ingest_id);
    toast.success('Done — saved to memory and available for questions');
    invalidateMemoryCaches();
  }
}

function computeNextPollDelayMs(): number {
  if (consecutivePollErrors <= 0) {
    return INGEST_LIMITS.POLL_INTERVAL_MS;
  }
  return Math.min(
    INGEST_LIMITS.POLL_INTERVAL_MS * Math.pow(2, consecutivePollErrors),
    INGEST_LIMITS.MAX_BACKOFF_MS,
  );
}

async function runPollCycle(): Promise<void> {
  pollTimerId = null;
  if (isPollInFlight || activeSubscribers <= 0 || !isDocumentVisible()) {
    return;
  }

  const pollable = getPollableDrafts();
  if (pollable.length === 0) {
    consecutivePollErrors = 0;
    return;
  }

  isPollInFlight = true;
  let encounteredTransientError = false;

  try {
    for (const draft of pollable) {
      if (!isDocumentVisible() || activeSubscribers <= 0) break;
      try {
        const updated = await getIngest(draft.ingest_id);
        useIngestStore.getState().upsertDraft(updated);
        markIndexedIfNeeded(updated);
      } catch (err) {
        if (
          err instanceof ApiError &&
          (err.status === 401 || err.status === 403 || err.status === 404)
        ) {
          if (err.status === 404) {
            useIngestStore.getState().removeDraft(draft.ingest_id);
          }
          continue;
        }
        encounteredTransientError = true;
      }
    }
  } finally {
    isPollInFlight = false;
  }

  if (encounteredTransientError) {
    consecutivePollErrors = Math.min(consecutivePollErrors + 1, 5);
  } else {
    consecutivePollErrors = 0;
  }

  scheduleNextPoll();
}

function scheduleNextPoll(): void {
  clearPollTimer();
  if (activeSubscribers <= 0 || isPollInFlight || !isDocumentVisible()) {
    return;
  }
  if (getPollableDrafts().length === 0) {
    consecutivePollErrors = 0;
    return;
  }

  const delay = computeNextPollDelayMs();
  pollTimerId = setTimeout(() => {
    void runPollCycle();
  }, delay);
}

function handleVisibilityChange(): void {
  if (!isDocumentVisible()) {
    clearPollTimer();
    return;
  }
  scheduleNextPoll();
}

function attachVisibilityListener(): void {
  if (visibilityListenerAttached || typeof document === 'undefined') return;
  document.addEventListener('visibilitychange', handleVisibilityChange);
  visibilityListenerAttached = true;
}

function detachVisibilityListener(): void {
  if (!visibilityListenerAttached || typeof document === 'undefined') return;
  document.removeEventListener('visibilitychange', handleVisibilityChange);
  visibilityListenerAttached = false;
}

registerIngestResetListener(() => {
  clearPollTimer();
  isPollInFlight = false;
  consecutivePollErrors = 0;
  hydrationPromise = null;
  indexedNotifiedIds.clear();
});

export interface UseIngestOptions {
  autoHydrate?: boolean;
}

export function useIngest(options: UseIngestOptions = {}) {
  const { autoHydrate = true } = options;

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const draftsMap = useIngestStore((s) => s.drafts);
  const orderedIds = useIngestStore((s) => s.orderedIds);
  const activeDraftId = useIngestStore((s) => s.activeDraftId);
  const isHydrated = useIngestStore((s) => s.isHydrated);
  const isHydrating = useIngestStore((s) => s.isHydrating);
  const isSubmitting = useIngestStore((s) => s.isSubmitting);
  const lastError = useIngestStore((s) => s.lastError);

  const upsertDraft = useIngestStore((s) => s.upsertDraft);
  const setDrafts = useIngestStore((s) => s.setDrafts);
  const setActiveDraftId = useIngestStore((s) => s.setActiveDraftId);
  const setHydrating = useIngestStore((s) => s.setHydrating);
  const setSubmitting = useIngestStore((s) => s.setSubmitting);
  const setLastError = useIngestStore((s) => s.setLastError);

  const drafts = useMemo(
    () => orderedIds.map((id) => draftsMap[id]).filter((d): d is IngestDraftDTO => Boolean(d)),
    [orderedIds, draftsMap],
  );

  const activeDrafts = useMemo(
    () => drafts.filter((draft) => draft.status !== 'DISCARDED'),
    [drafts],
  );

  const hasPollable = useMemo(
    () => drafts.some((draft) => POLLABLE_INGEST_STATUSES.has(draft.status)),
    [drafts],
  );

  const hydrateActiveDrafts = useCallback(
    async (force = false, conversationId?: string | null): Promise<IngestDraftDTO[]> => {
      const state = useIngestStore.getState();
      if (!force && state.isHydrated && !conversationId) {
        return Object.values(state.drafts);
      }
      if (hydrationPromise && !conversationId) {
        return hydrationPromise;
      }

      setHydrating(true);
      const promise = (async () => {
        try {
          const items = await listIngests(
            'active',
            conversationId ? { conversationId } : undefined,
          );
          setDrafts(items);
          for (const item of items) {
            if (item.status === 'INDEXED') {
              indexedNotifiedIds.add(item.ingest_id);
            }
          }
          scheduleNextPoll();
          return items;
        } catch (err) {
          setHydrating(false);
          const message = err instanceof Error ? err.message : 'Unable to load pending uploads.';
          setLastError(message);
          return [];
        } finally {
          if (!conversationId) {
            hydrationPromise = null;
          }
        }
      })();

      if (!conversationId) {
        hydrationPromise = promise;
      }
      return promise;
    },
    [setDrafts, setHydrating, setLastError],
  );

  useEffect(() => {
    activeSubscribers += 1;
    attachVisibilityListener();
    if (hasPollable) {
      scheduleNextPoll();
    }

    return () => {
      activeSubscribers = Math.max(0, activeSubscribers - 1);
      if (activeSubscribers === 0) {
        clearPollTimer();
        detachVisibilityListener();
      }
    };
  }, [hasPollable]);

  useEffect(() => {
    if (!autoHydrate || !isAuthenticated || isHydrated) return;
    void hydrateActiveDrafts();
  }, [autoHydrate, isAuthenticated, isHydrated, hydrateActiveDrafts]);

  const submitIngest = useCallback(
    async (
      input: {
        text?: string;
        files?: File[];
        conversationId?: string | null;
        chatOrigin?: boolean;
      },
      mutationOptions?: MutationRequestOptions,
    ): Promise<IngestSubmitResponseDTO> => {
      setSubmitting(true);
      setLastError(null);
      try {
        const res = await apiSubmitIngest(input, mutationOptions);
        const now = new Date().toISOString();
        const resolvedConvId = res.conversation_id ?? input.conversationId ?? null;
        const resolvedChatId =
          res.chat_id ?? (resolvedConvId ? toChatRouteId(resolvedConvId) : null);

        const initialDraft: IngestDraftDTO = {
          ingest_id: res.ingest_id,
          status: res.status,
          review_revision: res.review_revision,
          display_stage: res.display_stage,
          display_message: res.display_message,
          can_review: res.can_review,
          can_retry: res.can_retry,
          conversation_id: resolvedConvId,
          chat_id: resolvedChatId,
          title: null,
          summary: null,
          topics: [],
          entities: [],
          claims: [],
          sources: (input.files ?? []).map((file, idx) => ({
            source_id: `pending_${idx}_${file.name}`,
            source_kind: 'file',
            original_filename: file.name,
            byte_size: file.size,
            page_count: null,
            char_count: null,
            extraction_status: 'PENDING',
          })),
          extracted_text_preview: input.text?.trim() || null,
          warnings: [],
          conflicts: [],
          failure: null,
          created_at: now,
          updated_at: now,
        };

        upsertDraft(initialDraft);
        setActiveDraftId(res.ingest_id);

        if (input.chatOrigin && resolvedConvId && !useChatStore.getState().conversationId) {
          useChatStore.getState().setConversationId(resolvedConvId, resolvedChatId);
          if (
            resolvedChatId &&
            /^[a-f0-9]{32}$/.test(resolvedChatId) &&
            typeof window !== 'undefined'
          ) {
            const targetPath = `/chat/${resolvedChatId}`;
            if (window.location.pathname !== targetPath) {
              window.history.replaceState(window.history.state, '', targetPath);
            }
          }
        }

        consecutivePollErrors = 0;
        scheduleNextPoll();
        toast.success(res.message || 'Upload received—processing.');
        return res;
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Upload failed. Please try again.';
        setLastError(message);
        toast.error(message);
        throw err;
      } finally {
        setSubmitting(false);
      }
    },
    [setActiveDraftId, setLastError, setSubmitting, upsertDraft],
  );

  const refreshDraftOnConflict = useCallback(
    async (ingestId: string, err: ApiError): Promise<IngestDraftDTO> => {
      const latest = err.latestDraft ?? (await getIngest(ingestId));
      upsertDraft(latest);
      toast.info('Draft updated. Loaded the latest version for review.');
      return latest;
    },
    [upsertDraft],
  );

  const patchDraft = useCallback(
    async (ingestId: string, payload: PatchIngestPayloadDTO): Promise<IngestDraftDTO> => {
      try {
        const updated = await apiPatchIngest(ingestId, payload);
        upsertDraft(updated);
        return updated;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          await refreshDraftOnConflict(ingestId, err);
        }
        throw err;
      }
    },
    [refreshDraftOnConflict, upsertDraft],
  );

  const confirmDraft = useCallback(
    async (ingestId: string, payload: ConfirmIngestPayloadDTO): Promise<IngestDraftDTO> => {
      try {
        const updated = await apiConfirmIngest(ingestId, payload);
        upsertDraft(updated);
        if (updated.status === 'INDEXED') {
          markIndexedIfNeeded(updated);
        } else if (updated.status === 'AWAITING_REVIEW') {
          toast.info('Merged draft ready for review before saving.');
        } else if (POLLABLE_INGEST_STATUSES.has(updated.status)) {
          consecutivePollErrors = 0;
          scheduleNextPoll();
        }
        return updated;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          await refreshDraftOnConflict(ingestId, err);
        }
        throw err;
      }
    },
    [refreshDraftOnConflict, upsertDraft],
  );

  const resolveConflict = useCallback(
    async (
      conflictId: string,
      ingestId: string,
      action: IngestConflictAction,
      reviewRevision?: number,
    ): Promise<IngestDraftDTO> => {
      try {
        const res = await apiResolveConflict(conflictId, {
          action,
          review_revision: reviewRevision,
        });
        const updated = res.draft ?? (await getIngest(ingestId));
        upsertDraft(updated);
        if (updated.status === 'INDEXED') {
          markIndexedIfNeeded(updated);
        } else {
          void getRegisteredQueryClient()?.invalidateQueries({ queryKey: ['conflicts'] });
          if (updated.status === 'AWAITING_REVIEW' && action === 'MERGE') {
            toast.info('Merged draft ready for review before saving.');
          } else if (POLLABLE_INGEST_STATUSES.has(updated.status)) {
            consecutivePollErrors = 0;
            scheduleNextPoll();
          }
        }
        return updated;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          await refreshDraftOnConflict(ingestId, err);
        }
        throw err;
      }
    },
    [refreshDraftOnConflict, upsertDraft],
  );

  const discardDraft = useCallback(
    async (ingestId: string, reviewRevision?: number): Promise<void> => {
      await apiDiscardIngest(
        ingestId,
        reviewRevision !== undefined ? { review_revision: reviewRevision } : undefined,
      );
      const existing = useIngestStore.getState().drafts[ingestId];
      if (existing) {
        upsertDraft({
          ...existing,
          status: 'DISCARDED',
          updated_at: new Date().toISOString(),
        });
      }
      toast.info('Upload draft discarded.');
    },
    [upsertDraft],
  );

  const retryDraft = useCallback(
    async (ingestId: string): Promise<IngestDraftDTO> => {
      const updated = await apiRetryIngest(ingestId);
      upsertDraft(updated);
      consecutivePollErrors = 0;
      scheduleNextPoll();
      toast.success('Retrying upload processing.');
      return updated;
    },
    [upsertDraft],
  );

  const fetchDraftAssertions = useCallback(
    async (ingestId: string, limit = 20, offset = 0): Promise<IngestAssertionListResponseDTO> => {
      return apiListIngestAssertions(ingestId, { limit, offset });
    },
    [],
  );

  const submitDraftCorrection = useCallback(
    async (
      ingestId: string,
      payload: IngestCorrectionPayloadDTO,
    ): Promise<IngestCorrectionResponseDTO> => {
      try {
        const res = await apiSubmitIngestCorrection(ingestId, payload);
        const existing = useIngestStore.getState().drafts[ingestId];
        if (existing) {
          upsertDraft({
            ...existing,
            status: (res.status as IngestDraftDTO['status']) || 'QUEUED',
            review_revision: res.review_revision,
            source_revision_id: res.source_revision_id,
            analysis_status: res.analysis_status || 'STALE',
            updated_at: new Date().toISOString(),
          });
        } else {
          const latest = await getIngest(ingestId);
          upsertDraft(latest);
        }
        consecutivePollErrors = 0;
        scheduleNextPoll();
        toast.info(res.message || 'Correction received—re-analysis queued.');
        return res;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          await refreshDraftOnConflict(ingestId, err);
        }
        throw err;
      }
    },
    [refreshDraftOnConflict, upsertDraft],
  );

  return {
    drafts,
    activeDrafts,
    activeDraftId,
    isHydrated,
    isHydrating,
    isSubmitting,
    lastError,
    setActiveDraftId,
    hydrateActiveDrafts,
    submitIngest,
    patchDraft,
    confirmDraft,
    resolveConflict,
    discardDraft,
    retryDraft,
    fetchDraftAssertions,
    submitDraftCorrection,
  };
}
