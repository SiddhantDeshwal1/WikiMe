import { create } from 'zustand';
import type { IngestDraftDTO, IngestStatus, RejectedFileDTO } from '@/lib/dtos';

export const POLLABLE_INGEST_STATUSES: ReadonlySet<IngestStatus> = new Set<IngestStatus>([
  'QUEUED',
  'EXTRACTING',
  'ANALYZING',
  'INDEXING',
]);

export function isDraftPollable(draft: Pick<IngestDraftDTO, 'status' | 'source_state'>): boolean {
  if (POLLABLE_INGEST_STATUSES.has(draft.status)) {
    return true;
  }
  return draft.source_state === 'received' || draft.source_state === 'organizing';
}

export interface IngestState {
  drafts: Record<string, IngestDraftDTO>;
  orderedIds: string[];
  activeDraftId: string | null;
  batchId: string | null;
  rejectedFiles: RejectedFileDTO[];
  isHydrated: boolean;
  isHydrating: boolean;
  isSubmitting: boolean;
  lastError: string | null;

  upsertDraft: (draft: IngestDraftDTO) => void;
  setDrafts: (drafts: IngestDraftDTO[]) => void;
  removeDraft: (ingestId: string) => void;
  setActiveDraftId: (ingestId: string | null) => void;
  setBatchMeta: (meta: { batchId?: string | null; rejectedFiles?: RejectedFileDTO[] }) => void;
  clearRejectedFiles: () => void;
  setHydrating: (val: boolean) => void;
  setSubmitting: (val: boolean) => void;
  setLastError: (error: string | null) => void;
  resetIngests: () => void;
}

type ResetListener = () => void;
const resetListeners = new Set<ResetListener>();

export function registerIngestResetListener(listener: ResetListener): () => void {
  resetListeners.add(listener);
  return () => {
    resetListeners.delete(listener);
  };
}

function sortIdsByRecency(drafts: Record<string, IngestDraftDTO>): string[] {
  return Object.values(drafts)
    .sort((a, b) => {
      const timeA = Date.parse(a.created_at || a.updated_at || '') || 0;
      const timeB = Date.parse(b.created_at || b.updated_at || '') || 0;
      return timeB - timeA;
    })
    .map((d) => d.ingest_id);
}

export const useIngestStore = create<IngestState>((set) => ({
  drafts: {},
  orderedIds: [],
  activeDraftId: null,
  batchId: null,
  rejectedFiles: [],
  isHydrated: false,
  isHydrating: false,
  isSubmitting: false,
  lastError: null,

  upsertDraft: (draft: IngestDraftDTO) => {
    set((state) => {
      const existing = state.drafts[draft.ingest_id];
      const mergedDraft: IngestDraftDTO = existing
        ? {
            ...draft,
            batch_id: draft.batch_id ?? existing.batch_id,
            source_state: draft.source_state ?? existing.source_state,
            enrichment_status: draft.enrichment_status ?? existing.enrichment_status,
            rejected_files: draft.rejected_files ?? existing.rejected_files,
            suggested_tags: draft.suggested_tags ?? existing.suggested_tags,
            tags: draft.tags ?? existing.tags,
            units: draft.units ?? existing.units,
          }
        : draft;
      const nextDrafts = {
        ...state.drafts,
        [draft.ingest_id]: mergedDraft,
      };
      const exists = state.orderedIds.includes(draft.ingest_id);
      const nextOrderedIds = exists ? state.orderedIds : [draft.ingest_id, ...state.orderedIds];
      return {
        drafts: nextDrafts,
        orderedIds: nextOrderedIds,
        activeDraftId: state.activeDraftId ?? draft.ingest_id,
        batchId: mergedDraft.batch_id ?? state.batchId,
      };
    });
  },

  setDrafts: (incoming: IngestDraftDTO[]) => {
    set((state) => {
      const nextDrafts: Record<string, IngestDraftDTO> = { ...state.drafts };
      for (const draft of incoming) {
        const existing = nextDrafts[draft.ingest_id];
        if (
          !existing ||
          draft.review_revision >= existing.review_revision ||
          draft.status !== existing.status ||
          draft.updated_at !== existing.updated_at ||
          draft.source_state !== existing.source_state ||
          draft.enrichment_status !== existing.enrichment_status
        ) {
          nextDrafts[draft.ingest_id] = draft;
        }
      }
      const nextOrderedIds = sortIdsByRecency(nextDrafts);
      return {
        drafts: nextDrafts,
        orderedIds: nextOrderedIds,
        isHydrated: true,
        isHydrating: false,
        activeDraftId:
          state.activeDraftId && nextDrafts[state.activeDraftId]
            ? state.activeDraftId
            : (nextOrderedIds[0] ?? null),
      };
    });
  },

  removeDraft: (ingestId: string) => {
    set((state) => {
      const nextDrafts = { ...state.drafts };
      delete nextDrafts[ingestId];
      const nextOrderedIds = state.orderedIds.filter((id) => id !== ingestId);
      return {
        drafts: nextDrafts,
        orderedIds: nextOrderedIds,
        activeDraftId:
          state.activeDraftId === ingestId ? (nextOrderedIds[0] ?? null) : state.activeDraftId,
      };
    });
  },

  setActiveDraftId: (ingestId: string | null) => set({ activeDraftId: ingestId }),
  setBatchMeta: (meta: { batchId?: string | null; rejectedFiles?: RejectedFileDTO[] }) =>
    set((state) => ({
      batchId: meta.batchId !== undefined ? meta.batchId : state.batchId,
      rejectedFiles: meta.rejectedFiles !== undefined ? meta.rejectedFiles : state.rejectedFiles,
    })),
  clearRejectedFiles: () => set({ rejectedFiles: [] }),
  setHydrating: (val: boolean) => set({ isHydrating: val }),
  setSubmitting: (val: boolean) => set({ isSubmitting: val }),
  setLastError: (error: string | null) => set({ lastError: error }),

  resetIngests: () => {
    for (const listener of resetListeners) {
      try {
        listener();
      } catch {
        // Ignore cleanup errors during session reset
      }
    }
    set({
      drafts: {},
      orderedIds: [],
      activeDraftId: null,
      batchId: null,
      rejectedFiles: [],
      isHydrated: false,
      isHydrating: false,
      isSubmitting: false,
      lastError: null,
    });
  },
}));
