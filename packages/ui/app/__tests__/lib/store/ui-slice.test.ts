/**
 * Contract under test — lib/store/ui-slice.ts (useUIStore)
 *
 * Initial state:
 *  - isSidebarOpen: true, isSettingsOpen: false, activeModal: null,
 *    tooltips: {}, theme: 'system'.
 *  - layoutDensity initializes from localStorage key "layoutDensity"
 *    (falling back to "spaced") and mirrors the resolved value onto
 *    document.documentElement's "data-density" attribute at module load.
 *  - accessibility initializes from localStorage "fangorn:a11y:settings"
 *    (validated; defaults when absent/corrupt) and is applied to <html>
 *    (data-a11y-* attributes, root font size) at module load.
 *
 * Actions:
 *  - toggleSidebar(): flips isSidebarOpen each call.
 *  - openSettings()/closeSettings(): set isSettingsOpen true/false.
 *  - openModal(id): sets activeModal to id; closeModal(): back to null.
 *  - showTooltip(id): marks tooltips[id] = true without dropping others.
 *  - hideTooltip(id): removes the key entirely (not set to false),
 *    leaving other tooltip entries intact.
 *  - setTheme(theme): updates state.theme AND persists to
 *    localStorage("theme").
 *  - setLayoutDensity(density): updates state.layoutDensity, persists to
 *    localStorage("layoutDensity"), and sets the "data-density" attribute
 *    on <html>.
 *  - setAccessibility(settings): updates state, persists, and re-applies to
 *    <html>.
 *  - All setters swallow (and log) storage errors — quota exceeded or
 *    storage denied — keeping the in-memory change.
 */

describe("useUIStore", () => {
  // Fresh module registry per test so the module-load-time initDensity()
  // behavior can be exercised with different localStorage preconditions.
  let useUIStore: typeof import("@/lib/store/ui-slice").useUIStore;

  const loadStore = () => {
    jest.isolateModules(() => {

      useUIStore = require("@/lib/store/ui-slice").useUIStore;
    });
    return useUIStore;
  };

  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute("data-density");
  });

  describe("initial state", () => {
    it("has documented defaults", () => {
      const store = loadStore();
      const s = store.getState();
      expect(s.isSidebarOpen).toBe(true);
      expect(s.isSettingsOpen).toBe(false);
      expect(s.activeModal).toBeNull();
      expect(s.tooltips).toEqual({});
      expect(s.theme).toBe("system");
    });

    it("defaults layoutDensity to 'spaced' and reflects it on <html> when nothing is stored", () => {
      const store = loadStore();
      expect(store.getState().layoutDensity).toBe("spaced");
      expect(document.documentElement.getAttribute("data-density")).toBe(
        "spaced",
      );
    });

    it("initializes layoutDensity from localStorage when present", () => {
      localStorage.setItem("layoutDensity", "compressed");
      const store = loadStore();
      expect(store.getState().layoutDensity).toBe("compressed");
      expect(document.documentElement.getAttribute("data-density")).toBe(
        "compressed",
      );
    });
  });

  describe("accessibility", () => {
    const reset = () => {
      const root = document.documentElement;
      root.removeAttribute("style");
      Array.from(root.attributes)
        .filter((a) => a.name.startsWith("data-a11y"))
        .forEach((a) => root.removeAttribute(a.name));
    };
    beforeEach(reset);
    afterAll(reset);

    it("defaults when nothing is stored and leaves <html> untouched", () => {
      const store = loadStore();
      expect(store.getState().accessibility.textSize).toBe(100);
      expect(store.getState().accessibility.highContrast).toBe(false);
      expect(document.documentElement.style.fontSize).toBe("");
      expect(document.documentElement.hasAttribute("data-a11y-contrast")).toBe(false);
    });

    it("loads saved settings and applies them to <html> at module load", () => {
      localStorage.setItem(
        "fangorn:a11y:settings",
        JSON.stringify({ textSize: 150, highContrast: true }),
      );
      const store = loadStore();
      expect(store.getState().accessibility.textSize).toBe(150);
      expect(document.documentElement.style.fontSize).toBe("150%");
      expect(document.documentElement.getAttribute("data-a11y-contrast")).toBe("on");
    });

    it("falls back to defaults for corrupt stored settings", () => {
      localStorage.setItem("fangorn:a11y:settings", "{nope");
      const store = loadStore();
      expect(store.getState().accessibility.textSize).toBe(100);
    });

    it("setAccessibility updates state, persists, and applies to <html>", () => {
      const store = loadStore();
      store.getState().setAccessibility({
        ...store.getState().accessibility,
        textSize: 125,
        reduceMotion: true,
      });
      expect(store.getState().accessibility.textSize).toBe(125);
      expect(JSON.parse(localStorage.getItem("fangorn:a11y:settings")!).reduceMotion).toBe(true);
      expect(document.documentElement.style.fontSize).toBe("125%");
      expect(document.documentElement.getAttribute("data-a11y-motion")).toBe("on");
    });
  });

  describe("sidebar", () => {
    it("toggleSidebar flips the flag on each call", () => {
      const store = loadStore();
      expect(store.getState().isSidebarOpen).toBe(true);
      store.getState().toggleSidebar();
      expect(store.getState().isSidebarOpen).toBe(false);
      store.getState().toggleSidebar();
      expect(store.getState().isSidebarOpen).toBe(true);
    });
  });

  describe("settings", () => {
    it("openSettings / closeSettings set the flag", () => {
      const store = loadStore();
      store.getState().openSettings();
      expect(store.getState().isSettingsOpen).toBe(true);
      store.getState().closeSettings();
      expect(store.getState().isSettingsOpen).toBe(false);
    });
  });

  describe("modals", () => {
    it("openModal records the modal id and closeModal clears it", () => {
      const store = loadStore();
      store.getState().openModal("share-dialog");
      expect(store.getState().activeModal).toBe("share-dialog");

      store.getState().openModal("delete-confirm");
      expect(store.getState().activeModal).toBe("delete-confirm");

      store.getState().closeModal();
      expect(store.getState().activeModal).toBeNull();
    });
  });

  describe("tooltips", () => {
    it("showTooltip marks a tooltip visible without clobbering others", () => {
      const store = loadStore();
      store.getState().showTooltip("a");
      store.getState().showTooltip("b");
      expect(store.getState().tooltips).toEqual({ a: true, b: true });
    });

    it("hideTooltip removes only the named key entirely", () => {
      const store = loadStore();
      store.getState().showTooltip("a");
      store.getState().showTooltip("b");
      store.getState().hideTooltip("a");

      const tooltips = store.getState().tooltips;
      expect(tooltips).toEqual({ b: true });
      // Key is deleted, not set to false
      expect(Object.prototype.hasOwnProperty.call(tooltips, "a")).toBe(false);
    });

    it("hideTooltip on an unknown id leaves state unchanged", () => {
      const store = loadStore();
      store.getState().showTooltip("only");
      store.getState().hideTooltip("missing");
      expect(store.getState().tooltips).toEqual({ only: true });
    });
  });

  describe("theme", () => {
    it("setTheme updates state and persists to localStorage", () => {
      const store = loadStore();
      store.getState().setTheme("dark");
      expect(store.getState().theme).toBe("dark");
      expect(localStorage.getItem("theme")).toBe("dark");
    });
  });

  describe("storage errors", () => {
    function denyStorage() {
      const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
      const setItem = jest
        .spyOn(Storage.prototype, "setItem")
        .mockImplementation(() => {
          throw new DOMException("full", "QuotaExceededError");
        });
      return () => {
        setItem.mockRestore();
        errorSpy.mockRestore();
      };
    }

    it("setTheme keeps the new theme when storage throws", () => {
      const store = loadStore();
      const restore = denyStorage();
      try {
        expect(() => store.getState().setTheme("dark")).not.toThrow();
        expect(store.getState().theme).toBe("dark");
      } finally {
        restore();
      }
    });

    it("setAccessibility keeps and applies the settings, and logs, when storage throws", () => {
      const store = loadStore();
      const restore = denyStorage();
      try {
        const errorSpy = console.error as jest.Mock;
        expect(() =>
          store.getState().setAccessibility({
            ...store.getState().accessibility,
            textSize: 125,
            highContrast: true,
          }),
        ).not.toThrow();
        expect(store.getState().accessibility.textSize).toBe(125);
        expect(document.documentElement.style.fontSize).toBe("125%");
        expect(document.documentElement.getAttribute("data-a11y-contrast")).toBe("on");
        expect(errorSpy).toHaveBeenCalledWith(
          "Failed to persist accessibility:",
          expect.anything(),
        );
      } finally {
        restore();
        document.documentElement.removeAttribute("style");
        document.documentElement.removeAttribute("data-a11y-contrast");
      }
    });

    it("setLayoutDensity still applies the density when storage throws", () => {
      const store = loadStore();
      const restore = denyStorage();
      try {
        expect(() =>
          store.getState().setLayoutDensity("compressed"),
        ).not.toThrow();
        expect(store.getState().layoutDensity).toBe("compressed");
        expect(document.documentElement.getAttribute("data-density")).toBe(
          "compressed",
        );
      } finally {
        restore();
      }
    });
  });

  describe("layout density", () => {
    it("setLayoutDensity updates state, localStorage, and the <html> attribute", () => {
      const store = loadStore();
      store.getState().setLayoutDensity("compressed");

      expect(store.getState().layoutDensity).toBe("compressed");
      expect(localStorage.getItem("layoutDensity")).toBe("compressed");
      expect(document.documentElement.getAttribute("data-density")).toBe(
        "compressed",
      );

      store.getState().setLayoutDensity("spaced");
      expect(store.getState().layoutDensity).toBe("spaced");
      expect(localStorage.getItem("layoutDensity")).toBe("spaced");
      expect(document.documentElement.getAttribute("data-density")).toBe(
        "spaced",
      );
    });
  });
});
