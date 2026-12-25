'use client';

import { useCallback, useEffect, useMemo } from 'react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';
import {
  ApiError,
  type MutationRequestOptions,
  confirmIngest as apiConfirmIngest,
  decideIngestUnit as apiDecideIngestUnit,
  discardIngest as apiDiscardIngest,
  getIngest,
  getRegisteredQueryClient,
  listIngestAssertions as apiListIngestAssertions,
  listIngestUnits as apiListIngestUnits,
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
  IngestBatchSubmitResponseDTO,
  IngestConflictAction,
  IngestCorrectionPayloadDTO,
  IngestCorrectionResponseDTO,
  IngestDraftDTO,
  PatchIngestPayloadDTO,
  UnitDecisionPayloadDTO,
  UnitDecisionResponseDTO,
  UnitListResponseDTO,
} from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { isDraftPollable, registerIngestResetListener, useIngestStore } from '@/stores/ingestStore';

const POLL_CONCURRENCY = 3;

let pollTimerId: ReturnType<typeof setTimeout> | null = null;
let isPollInFlight = false;
let pollGeneration = 0;
let consecutivePollErrors = 0;
let activeSubscribers = 0;
let hydrationPromise: Promise<IngestDraftDTO[]> | null = null;
let visibilityListenerAttached = false;
const indexedNotifiedIds = new Set<string>();
const sourceSearchableNotifiedIds = new Set<string>();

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
  return Object.values(drafts).filter(isDraftPollable);
}

function invalidateSourceSearchableCaches(): void {
  const client = getRegisteredQueryClient();
  if (client) {
    void client.invalidateQueries({ queryKey: ['memories'] });
    void client.invalidateQueries({ queryKey: ['search'] });
  }
}

function invalidateMemoryCaches(): void {
  const client = getRegisteredQueryClient();
  if (client) {
    void client.invalidateQueries({ queryKey: ['memories'] });
    void client.invalidateQueries({ queryKey: ['search'] });
    void client.invalidateQueries({ queryKey: ['conflicts'] });
  }
}

function notifyLifecycleMilestones(draft: IngestDraftDTO): void {
  if (
    draft.source_state === 'source_searchable' &&
    !sourceSearchableNotifiedIds.has(draft.ingest_id)
  ) {
    sourceSearchableNotifiedIds.add(draft.ingest_id);
    invalidateSourceSearchableCaches();
  }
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

  const cycleGeneration = pollGeneration;
  isPollInFlight = true;
  let encounteredTransientError = false;

  try {
    for (let i = 0; i < pollable.length; i += POLL_CONCURRENCY) {
      if (cycleGeneration !== pollGeneration || !isDocumentVisible() || activeSubscribers <= 0) {
        return;
      }

      const batch = pollable.slice(i, i + POLL_CONCURRENCY);
      const settled = await Promise.allSettled(
        batch.map(async (draft) => {
          const updated = await getIngest(draft.ingest_id);
          return { draftId: draft.ingest_id, updated };
        }),
      );

      if (cycleGeneration !== pollGeneration) {
        return;
      }

      for (let idx = 0; idx < settled.length; idx += 1) {
        const result = settled[idx];
        const draftId = batch[idx].ingest_id;

        if (result.status === 'fulfilled') {
          useIngestStore.getState().upsertDraft(result.value.updated);
          notifyLifecycleMilestones(result.value.updated);
          continue;
        }

        const err = result.reason;
        if (
          err instanceof ApiError &&
          (err.status === 401 || err.status === 403 || err.status === 404)
        ) {
          if (err.status === 404) {
            useIngestStore.getState().removeDraft(draftId);
          }
          continue;
        }
        encounteredTransientError = true;
      }
    }
  } finally {
    if (cycleGeneration === pollGeneration) {
      isPollInFlight = false;
    }
  }

  if (cycleGeneration !== pollGeneration) {
    return;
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
  pollGeneration += 1;
  clearPollTimer();
  isPollInFlight = false;
  consecutivePollErrors = 0;
  hydrationPromise = null;
  indexedNotifiedIds.clear();
  sourceSearchableNotifiedIds.clear();
});

export interface UseIngestOptions {
  autoHydrate?: boolean;
}

export function useIngest(options: UseIngestOptions = {}) {
  const { autoHydrate = true } = options;
  const router = useRouter();

  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const draftsMap = useIngestStore((s) => s.drafts);
  const orderedIds = useIngestStore((s) => s.orderedIds);
  const activeDraftId = useIngestStore((s) => s.activeDraftId);
  const batchId = useIngestStore((s) => s.batchId);
  const rejectedFiles = useIngestStore((s) => s.rejectedFiles);
  const isHydrated = useIngestStore((s) => s.isHydrated);
  const isHydrating = useIngestStore((s) => s.isHydrating);
  const isSubmitting = useIngestStore((s) => s.isSubmitting);
  const lastError = useIngestStore((s) => s.lastError);

  const upsertDraft = useIngestStore((s) => s.upsertDraft);
  const setDrafts = useIngestStore((s) => s.setDrafts);
  const setActiveDraftId = useIngestStore((s) => s.setActiveDraftId);
  const setBatchMeta = useIngestStore((s) => s.setBatchMeta);
  const clearRejectedFiles = useIngestStore((s) => s.clearRejectedFiles);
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

  const hasPollable = useMemo(() => drafts.some(isDraftPollable), [drafts]);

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
            if (item.source_state === 'source_searchable') {
              sourceSearchableNotifiedIds.add(item.ingest_id);
            }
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
    ): Promise<IngestBatchSubmitResponseDTO> => {
      setSubmitting(true);
      setLastError(null);
      try {
        const res = await apiSubmitIngest(input, mutationOptions);
        const first = res.items[0];
        if (!first) throw new Error('Upload returned no drafts. Please try again.');
        const now = new Date().toISOString();
        const resolvedConvId = first.conversation_id ?? input.conversationId ?? null;
        const resolvedChatId =
          first.chat_id ?? (resolvedConvId ? toChatRouteId(resolvedConvId) : null);

        for (const item of res.items) {
          const filename = item.source_filename ?? null;
          const file = filename
            ? input.files?.find((candidate) => candidate.name === filename)
            : null;
          const legacyFiles =
            !item.source_kind && res.items.length === 1 ? (input.files ?? []) : [];
          const initialDraft: IngestDraftDTO = {
            ingest_id: item.ingest_id,
            status: item.status,
            review_revision: item.review_revision,
            display_stage: item.display_stage,
            display_message: item.display_message,
            can_review: item.can_review,
            can_retry: item.can_retry,
            conversation_id: item.conversation_id ?? resolvedConvId,
            chat_id: item.chat_id ?? resolvedChatId,
            batch_id: res.batch_id ?? null,
            source_state: item.source_state ?? null,
            enrichment_status: item.enrichment_status ?? null,
            rejected_files: res.rejected_files,
            title: null,
            summary: null,
            topics: [],
            entities: [],
            claims: [],
            sources: (filename
              ? [{ name: filename, size: item.source_byte_size ?? file?.size ?? null }]
              : legacyFiles.map((legacyFile) => ({ name: legacyFile.name, size: legacyFile.size }))
            ).map((source, index) => ({
              source_id: `pending_${item.ingest_id}_${index}`,
              source_kind: 'file',
              original_filename: source.name,
              byte_size: source.size,
              page_count: null,
              char_count: null,
              extraction_status: 'PENDING',
            })),
            extracted_text_preview:
              item.source_kind === 'pasted_text' ? input.text?.trim() || null : null,
            warnings: [],
            conflicts: [],
            failure: null,
            created_at: now,
            updated_at: now,
          };
          upsertDraft(initialDraft);
          notifyLifecycleMilestones(initialDraft);
        }
        setActiveDraftId(first.ingest_id);
        setBatchMeta({ batchId: res.batch_id ?? null, rejectedFiles: res.rejected_files });

        if (input.chatOrigin && resolvedConvId && !useChatStore.getState().conversationId) {
          useChatStore.getState().setConversationId(resolvedConvId, resolvedChatId);
          if (
            resolvedChatId &&
            /^[a-f0-9]{32}$/.test(resolvedChatId) &&
            typeof window !== 'undefined'
          ) {
            const targetPath = `/chat/${resolvedChatId}`;
            if (window.location.pathname !== targetPath) {
              router.replace(targetPath, { scroll: false });
            }
          }
        }

        consecutivePollErrors = 0;
        scheduleNextPoll();
        toast.success(
          `${res.items.length} source${res.items.length === 1 ? '' : 's'} received for processing.`,
        );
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
    [router, setActiveDraftId, setBatchMeta, setLastError, setSubmitting, upsertDraft],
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
        notifyLifecycleMilestones(updated);
        if (updated.status === 'AWAITING_REVIEW') {
          toast.info('Merged draft ready for review before saving.');
        } else if (isDraftPollable(updated)) {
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
        notifyLifecycleMilestones(updated);
        if (updated.status !== 'INDEXED') {
          void getRegisteredQueryClient()?.invalidateQueries({ queryKey: ['conflicts'] });
          if (updated.status === 'AWAITING_REVIEW' && action === 'MERGE') {
            toast.info('Merged draft ready for review before saving.');
          } else if (isDraftPollable(updated)) {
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

  const fetchDraftUnits = useCallback(
    async (
      ingestId: string,
      params?: { publication_state?: string; limit?: number; offset?: number },
    ): Promise<UnitListResponseDTO> => {
      return apiListIngestUnits(ingestId, params);
    },
    [],
  );

  const decideDraftUnit = useCallback(
    async (
      ingestId: string,
      unitId: string,
      payload: UnitDecisionPayloadDTO,
    ): Promise<UnitDecisionResponseDTO> => {
      try {
        const res = await apiDecideIngestUnit(ingestId, unitId, payload);
        const existing = useIngestStore.getState().drafts[ingestId];
        if (existing?.units) {
          const updatedUnits = existing.units.map((u) => {
            if (u.id !== unitId) return u;
            if (res.unit) return res.unit;
            return {
              ...u,
              publication_state: res.publication_state,
              subject_scope: res.subject_scope ?? u.subject_scope,
              superseded_by_unit_id: res.superseded_by_unit_id ?? u.superseded_by_unit_id,
            };
          });
          upsertDraft({ ...existing, units: updatedUnits, updated_at: new Date().toISOString() });
        }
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
    batchId,
    rejectedFiles,
    isHydrated,
    isHydrating,
    isSubmitting,
    lastError,
    setActiveDraftId,
    clearRejectedFiles,
    hydrateActiveDrafts,
    submitIngest,
    patchDraft,
    confirmDraft,
    resolveConflict,
    discardDraft,
    retryDraft,
    fetchDraftAssertions,
    fetchDraftUnits,
    decideDraftUnit,
    submitDraftCorrection,
  };
}
