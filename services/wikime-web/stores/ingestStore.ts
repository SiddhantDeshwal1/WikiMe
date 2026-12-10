import { create } from 'zustand';
import type { IngestDraftDTO, IngestStatus } from '@/lib/dtos';

export const POLLABLE_INGEST_STATUSES: ReadonlySet<IngestStatus> = new Set<IngestStatus>([
  'QUEUED',
  'EXTRACTING',
  'ANALYZING',
  'INDEXING',
]);

export interface IngestState {
  drafts: Record<string, IngestDraftDTO>;
  orderedIds: string[];
  activeDraftId: string | null;
  isHydrated: boolean;
  isHydrating: boolean;
  isSubmitting: boolean;
  lastError: string | null;

  upsertDraft: (draft: IngestDraftDTO) => void;
  setDrafts: (drafts: IngestDraftDTO[]) => void;
  removeDraft: (ingestId: string) => void;
  setActiveDraftId: (ingestId: string | null) => void;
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
  isHydrated: false,
  isHydrating: false,
  isSubmitting: false,
  lastError: null,

  upsertDraft: (draft: IngestDraftDTO) => {
    set((state) => {
      const nextDrafts = {
        ...state.drafts,
        [draft.ingest_id]: draft,
      };
      const exists = state.orderedIds.includes(draft.ingest_id);
      const nextOrderedIds = exists ? state.orderedIds : [draft.ingest_id, ...state.orderedIds];
      return {
        drafts: nextDrafts,
        orderedIds: nextOrderedIds,
        activeDraftId: state.activeDraftId ?? draft.ingest_id,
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
          draft.updated_at !== existing.updated_at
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
      isHydrated: false,
      isHydrating: false,
      isSubmitting: false,
      lastError: null,
    });
  },
}));
