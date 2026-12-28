import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import type { EffortLevel, ModelProfileId } from '@/lib/dtos';

export type ComposerMode = 'chat' | 'upload';

function normalizeComposerMode(mode: unknown): ComposerMode {
  if (mode === 'upload' || mode === 'capture') {
    return 'upload';
  }
  return 'chat';
}

export interface UIState {
  isHistoryDrawerOpen: boolean;
  setHistoryDrawerOpen: (open: boolean) => void;
  toggleHistoryDrawer: () => void;

  isSearchModalOpen: boolean;
  setSearchModalOpen: (open: boolean) => void;
  toggleSearchModal: () => void;

  isLibraryDrawerOpen: boolean;
  setLibraryDrawerOpen: (open: boolean) => void;
  toggleLibraryDrawer: () => void;

  isIncognitoMode: boolean;
  toggleIncognitoMode: () => void;
  setIncognitoMode: (active: boolean) => void;

  isThinkModeActive: boolean;
  toggleThinkMode: () => void;
  setThinkMode: (active: boolean) => void;

  modelProfile: ModelProfileId;
  effort: EffortLevel;
  effortByProfile: Record<ModelProfileId, EffortLevel>;
  setModelProfile: (profile: ModelProfileId) => void;
  setEffort: (effort: EffortLevel) => void;
  hydrateModelPreferences: (prefs: {
    modelProfile?: ModelProfileId;
    effortEveryday?: EffortLevel;
    effortReasoning?: EffortLevel;
  }) => void;

  isQuickCaptureOpen: boolean;
  setQuickCaptureOpen: (open: boolean) => void;
  toggleQuickCapture: () => void;

  isSidebarExpanded: boolean;
  toggleSidebar: () => void;
  setSidebarExpanded: (expanded: boolean) => void;

  composerMode: ComposerMode;
  setComposerMode: (mode: ComposerMode | 'capture') => void;

  pinnedConversationIds: string[];
  lockedConversationIds: string[];
  conversationTitleOverrides: Record<string, string>;
  togglePinConversation: (conversationId: string) => void;
  toggleLockConversation: (conversationId: string) => void;
  setConversationTitleOverride: (conversationId: string, title: string | null) => void;
  clearConversationLocalMeta: (conversationId: string) => void;

  closeAllDrawers: () => void;
}

export const useUIStore = create<UIState>()(
  persist(
    (set) => ({
      isHistoryDrawerOpen: false,
      setHistoryDrawerOpen: (open: boolean) => set({ isHistoryDrawerOpen: open }),
      toggleHistoryDrawer: () =>
        set((state) => ({ isHistoryDrawerOpen: !state.isHistoryDrawerOpen })),

      isSearchModalOpen: false,
      setSearchModalOpen: (open: boolean) => set({ isSearchModalOpen: open }),
      toggleSearchModal: () => set((state) => ({ isSearchModalOpen: !state.isSearchModalOpen })),

      isLibraryDrawerOpen: false,
      setLibraryDrawerOpen: (open: boolean) => set({ isLibraryDrawerOpen: open }),
      toggleLibraryDrawer: () =>
        set((state) => ({ isLibraryDrawerOpen: !state.isLibraryDrawerOpen })),

      isIncognitoMode: false,
      toggleIncognitoMode: () => set((state) => ({ isIncognitoMode: !state.isIncognitoMode })),
      setIncognitoMode: (active: boolean) => set({ isIncognitoMode: active }),

      isThinkModeActive: false,
      toggleThinkMode: () =>
        set((state) => {
          const nextActive = !state.isThinkModeActive;
          const nextEffort: EffortLevel = nextActive ? 'high' : 'low';
          return {
            isThinkModeActive: nextActive,
            effort: nextEffort,
            effortByProfile: {
              ...state.effortByProfile,
              [state.modelProfile]: nextEffort,
            },
          };
        }),
      setThinkMode: (active: boolean) =>
        set((state) => {
          const nextEffort: EffortLevel = active ? 'high' : 'low';
          return {
            isThinkModeActive: active,
            effort: nextEffort,
            effortByProfile: {
              ...state.effortByProfile,
              [state.modelProfile]: nextEffort,
            },
          };
        }),

      modelProfile: 'everyday',
      effort: 'low',
      effortByProfile: {
        everyday: 'low',
        reasoning: 'high',
      },
      setModelProfile: (profile: ModelProfileId) =>
        set((state) => {
          const nextEffort =
            state.effortByProfile[profile] ?? (profile === 'reasoning' ? 'high' : 'low');
          return {
            modelProfile: profile,
            effort: nextEffort,
            isThinkModeActive: nextEffort === 'high',
          };
        }),
      setEffort: (nextEffort: EffortLevel) =>
        set((state) => ({
          effort: nextEffort,
          effortByProfile: {
            ...state.effortByProfile,
            [state.modelProfile]: nextEffort,
          },
          isThinkModeActive: nextEffort === 'high',
        })),
      hydrateModelPreferences: (prefs) =>
        set((state) => {
          const everydayEffort = prefs.effortEveryday ?? state.effortByProfile.everyday ?? 'low';
          const reasoningEffort =
            prefs.effortReasoning ?? state.effortByProfile.reasoning ?? 'high';
          const nextProfile = prefs.modelProfile ?? state.modelProfile;
          const nextEffortByProfile: Record<ModelProfileId, EffortLevel> = {
            everyday: everydayEffort,
            reasoning: reasoningEffort,
          };
          const nextEffort = nextEffortByProfile[nextProfile];
          return {
            modelProfile: nextProfile,
            effortByProfile: nextEffortByProfile,
            effort: nextEffort,
            isThinkModeActive: nextEffort === 'high',
          };
        }),

      isQuickCaptureOpen: false,
      setQuickCaptureOpen: (open: boolean) => set({ isQuickCaptureOpen: open }),
      toggleQuickCapture: () => set((state) => ({ isQuickCaptureOpen: !state.isQuickCaptureOpen })),

      isSidebarExpanded: true,
      toggleSidebar: () => set((state) => ({ isSidebarExpanded: !state.isSidebarExpanded })),
      setSidebarExpanded: (expanded: boolean) => set({ isSidebarExpanded: expanded }),

      composerMode: 'chat',
      setComposerMode: (mode: ComposerMode | 'capture') =>
        set({ composerMode: normalizeComposerMode(mode) }),

      pinnedConversationIds: [],
      lockedConversationIds: [],
      conversationTitleOverrides: {},
      togglePinConversation: (conversationId: string) =>
        set((state) => ({
          pinnedConversationIds: state.pinnedConversationIds.includes(conversationId)
            ? state.pinnedConversationIds.filter((id) => id !== conversationId)
            : [conversationId, ...state.pinnedConversationIds],
        })),
      toggleLockConversation: (conversationId: string) =>
        set((state) => ({
          lockedConversationIds: state.lockedConversationIds.includes(conversationId)
            ? state.lockedConversationIds.filter((id) => id !== conversationId)
            : [...state.lockedConversationIds, conversationId],
        })),
      setConversationTitleOverride: (conversationId: string, title: string | null) =>
        set((state) => {
          const next = { ...state.conversationTitleOverrides };
          const trimmed = title?.trim();
          if (trimmed) {
            next[conversationId] = trimmed;
          } else {
            delete next[conversationId];
          }
          return { conversationTitleOverrides: next };
        }),
      clearConversationLocalMeta: (conversationId: string) =>
        set((state) => {
          const nextOverrides = { ...state.conversationTitleOverrides };
          delete nextOverrides[conversationId];
          return {
            pinnedConversationIds: state.pinnedConversationIds.filter(
              (id) => id !== conversationId,
            ),
            lockedConversationIds: state.lockedConversationIds.filter(
              (id) => id !== conversationId,
            ),
            conversationTitleOverrides: nextOverrides,
          };
        }),

      closeAllDrawers: () =>
        set({
          isHistoryDrawerOpen: false,
          isSearchModalOpen: false,
          isLibraryDrawerOpen: false,
          isQuickCaptureOpen: false,
        }),
    }),
    {
      name: 'wikime-ui',
      skipHydration: true,
      partialize: (state) => ({
        isSidebarExpanded: state.isSidebarExpanded,
        pinnedConversationIds: state.pinnedConversationIds,
        lockedConversationIds: state.lockedConversationIds,
        conversationTitleOverrides: state.conversationTitleOverrides,
      }),
      onRehydrateStorage: () => (state) => {
        if (state) {
          state.composerMode = normalizeComposerMode(state.composerMode);
        }
      },
    },
  ),
);
