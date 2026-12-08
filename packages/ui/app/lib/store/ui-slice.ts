import { create } from 'zustand';
import { UIState } from '@/lib/store/types';
import {
  DEFAULT_ACCESSIBILITY_SETTINGS,
  applySettings,
  loadSettings,
  saveSettings,
} from '@/lib/accessibility/settings';

function initDensity(): "spaced" | "compressed" {
  if (typeof window === "undefined") return "spaced";
  const stored = localStorage.getItem("layoutDensity") as "spaced" | "compressed" | null;
  const value = stored || "spaced";
  document.documentElement.setAttribute("data-density", value);
  return value;
}

// Same pattern as initDensity: read the saved preference at module load and
// reflect it on <html>. A blocking script in the root layout already did this
// before first paint; re-applying here is idempotent.
function initAccessibility() {
  if (typeof window === "undefined") return { ...DEFAULT_ACCESSIBILITY_SETTINGS };
  const saved = loadSettings();
  applySettings(saved);
  return saved;
}

export const useUIStore = create<UIState>((set) => ({
  isSidebarOpen: true,
  isSettingsOpen: false,
  activeModal: null,
  tooltips: {},
  theme: 'system',
  layoutDensity: initDensity(),
  accessibility: initAccessibility(),

  toggleSidebar: () => {
    set((state) => ({ isSidebarOpen: !state.isSidebarOpen }));
  },

  openSettings: () => {
    set({ isSettingsOpen: true });
  },

  closeSettings: () => {
    set({ isSettingsOpen: false });
  },

  openModal: (modalId) => {
    set({ activeModal: modalId });
  },

  closeModal: () => {
    set({ activeModal: null });
  },

  showTooltip: (tooltipId) => {
    set((state) => ({
      tooltips: {
        ...state.tooltips,
        [tooltipId]: true,
      },
    }));
  },

  hideTooltip: (tooltipId) => {
    set((state) => {
      const newTooltips = { ...state.tooltips };
      delete newTooltips[tooltipId];
      return { tooltips: newTooltips };
    });
  },

  setTheme: (theme) => {
    set({ theme });
    if (typeof window !== 'undefined') {
      try {
        localStorage.setItem('theme', theme);
      } catch (error) {
        console.error('Failed to persist theme:', error);
      }
    }
  },

  setLayoutDensity: (density) => {
    set({ layoutDensity: density });
    if (typeof window !== 'undefined') {
      document.documentElement.setAttribute('data-density', density);
      try {
        localStorage.setItem('layoutDensity', density);
      } catch (error) {
        console.error('Failed to persist layoutDensity:', error);
      }
    }
  },

  setAccessibility: (settings) => {
    set({ accessibility: settings });
    if (typeof window !== 'undefined') {
      applySettings(settings);
      saveSettings(settings);
    }
  },
}));
