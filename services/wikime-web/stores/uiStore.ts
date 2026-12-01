import { create } from 'zustand';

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

  isQuickCaptureOpen: boolean;
  setQuickCaptureOpen: (open: boolean) => void;
  toggleQuickCapture: () => void;

  closeAllDrawers: () => void;
}

export const useUIStore = create<UIState>((set) => ({
  isHistoryDrawerOpen: false,
  setHistoryDrawerOpen: (open: boolean) => set({ isHistoryDrawerOpen: open }),
  toggleHistoryDrawer: () => set((state) => ({ isHistoryDrawerOpen: !state.isHistoryDrawerOpen })),

  isSearchModalOpen: false,
  setSearchModalOpen: (open: boolean) => set({ isSearchModalOpen: open }),
  toggleSearchModal: () => set((state) => ({ isSearchModalOpen: !state.isSearchModalOpen })),

  isLibraryDrawerOpen: false,
  setLibraryDrawerOpen: (open: boolean) => set({ isLibraryDrawerOpen: open }),
  toggleLibraryDrawer: () => set((state) => ({ isLibraryDrawerOpen: !state.isLibraryDrawerOpen })),

  isIncognitoMode: false,
  toggleIncognitoMode: () => set((state) => ({ isIncognitoMode: !state.isIncognitoMode })),
  setIncognitoMode: (active: boolean) => set({ isIncognitoMode: active }),

  isThinkModeActive: false,
  toggleThinkMode: () => set((state) => ({ isThinkModeActive: !state.isThinkModeActive })),
  setThinkMode: (active: boolean) => set({ isThinkModeActive: active }),

  isQuickCaptureOpen: false,
  setQuickCaptureOpen: (open: boolean) => set({ isQuickCaptureOpen: open }),
  toggleQuickCapture: () => set((state) => ({ isQuickCaptureOpen: !state.isQuickCaptureOpen })),

  closeAllDrawers: () =>
    set({
      isHistoryDrawerOpen: false,
      isSearchModalOpen: false,
      isLibraryDrawerOpen: false,
      isQuickCaptureOpen: false,
    }),
}));

export const useUiStore = useUIStore;
