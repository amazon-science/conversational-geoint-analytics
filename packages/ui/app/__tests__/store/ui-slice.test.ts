/**
 * Unit tests for lib/store/ui-slice.ts
 *
 * CONTRACT (derived from UIState in lib/store/types.ts and call sites):
 * - useUIStore is a zustand store with defaults:
 *   isSidebarOpen=true, isSettingsOpen=false, activeModal=null, tooltips={},
 *   theme='system', layoutDensity from localStorage ('spaced' fallback).
 * - Module load side-effect: layoutDensity is read from
 *   localStorage['layoutDensity'] and mirrored onto
 *   document.documentElement's data-density attribute.
 * - toggleSidebar flips isSidebarOpen.
 * - openSettings/closeSettings set isSettingsOpen true/false.
 * - openModal(id) sets activeModal=id; closeModal resets to null.
 * - showTooltip(id) marks tooltips[id]=true (preserving others);
 *   hideTooltip(id) removes the key entirely (preserving others).
 * - setTheme(theme) updates state AND persists to localStorage['theme'].
 * - setLayoutDensity(d) updates state, persists to
 *   localStorage['layoutDensity'], and sets the data-density attribute on
 *   the <html> element.
 */

import { useUIStore } from "@/lib/store/ui-slice";

const initialSnapshot = { ...useUIStore.getState() };

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-density");
  useUIStore.setState({ ...initialSnapshot }, true);
});

describe("initial state", () => {
  it("has the documented defaults", () => {
    const s = useUIStore.getState();
    expect(s.isSidebarOpen).toBe(true);
    expect(s.isSettingsOpen).toBe(false);
    expect(s.activeModal).toBeNull();
    expect(s.tooltips).toEqual({});
    expect(s.theme).toBe("system");
    expect(s.layoutDensity).toBe("spaced");
  });
});

describe("initDensity module-load behavior", () => {
  it("defaults to 'spaced' and stamps data-density when localStorage is empty", () => {
    let density: string | undefined;
    jest.isolateModules(() => {
      localStorage.removeItem("layoutDensity");

      const mod = require("@/lib/store/ui-slice");
      density = mod.useUIStore.getState().layoutDensity;
    });
    expect(density).toBe("spaced");
    expect(document.documentElement.getAttribute("data-density")).toBe(
      "spaced",
    );
  });

  it("restores a stored 'compressed' density and stamps the attribute", () => {
    let density: string | undefined;
    jest.isolateModules(() => {
      localStorage.setItem("layoutDensity", "compressed");

      const mod = require("@/lib/store/ui-slice");
      density = mod.useUIStore.getState().layoutDensity;
    });
    expect(density).toBe("compressed");
    expect(document.documentElement.getAttribute("data-density")).toBe(
      "compressed",
    );
  });
});

describe("sidebar", () => {
  it("toggleSidebar flips the flag both ways", () => {
    expect(useUIStore.getState().isSidebarOpen).toBe(true);
    useUIStore.getState().toggleSidebar();
    expect(useUIStore.getState().isSidebarOpen).toBe(false);
    useUIStore.getState().toggleSidebar();
    expect(useUIStore.getState().isSidebarOpen).toBe(true);
  });
});

describe("settings", () => {
  it("openSettings and closeSettings drive isSettingsOpen", () => {
    useUIStore.getState().openSettings();
    expect(useUIStore.getState().isSettingsOpen).toBe(true);
    useUIStore.getState().closeSettings();
    expect(useUIStore.getState().isSettingsOpen).toBe(false);
  });
});

describe("modals", () => {
  it("openModal stores the id; a second openModal replaces it", () => {
    useUIStore.getState().openModal("delete-chat");
    expect(useUIStore.getState().activeModal).toBe("delete-chat");
    useUIStore.getState().openModal("rename-chat");
    expect(useUIStore.getState().activeModal).toBe("rename-chat");
  });

  it("closeModal resets activeModal to null", () => {
    useUIStore.getState().openModal("delete-chat");
    useUIStore.getState().closeModal();
    expect(useUIStore.getState().activeModal).toBeNull();
  });
});

describe("tooltips", () => {
  it("showTooltip marks the tooltip visible and preserves others", () => {
    useUIStore.getState().showTooltip("tip-a");
    useUIStore.getState().showTooltip("tip-b");
    expect(useUIStore.getState().tooltips).toEqual({
      "tip-a": true,
      "tip-b": true,
    });
  });

  it("hideTooltip removes only the given key", () => {
    useUIStore.getState().showTooltip("tip-a");
    useUIStore.getState().showTooltip("tip-b");
    useUIStore.getState().hideTooltip("tip-a");
    const tooltips = useUIStore.getState().tooltips;
    expect(tooltips).toEqual({ "tip-b": true });
    expect("tip-a" in tooltips).toBe(false);
  });

  it("hideTooltip on an unknown id leaves state unchanged", () => {
    useUIStore.getState().showTooltip("tip-a");
    useUIStore.getState().hideTooltip("nonexistent");
    expect(useUIStore.getState().tooltips).toEqual({ "tip-a": true });
  });
});

describe("theme", () => {
  it("setTheme updates state and persists to localStorage", () => {
    useUIStore.getState().setTheme("dark");
    expect(useUIStore.getState().theme).toBe("dark");
    expect(localStorage.getItem("theme")).toBe("dark");
  });
});

describe("layout density", () => {
  it("setLayoutDensity updates state, localStorage, and the html attribute", () => {
    useUIStore.getState().setLayoutDensity("compressed");
    expect(useUIStore.getState().layoutDensity).toBe("compressed");
    expect(localStorage.getItem("layoutDensity")).toBe("compressed");
    expect(document.documentElement.getAttribute("data-density")).toBe(
      "compressed",
    );

    useUIStore.getState().setLayoutDensity("spaced");
    expect(useUIStore.getState().layoutDensity).toBe("spaced");
    expect(localStorage.getItem("layoutDensity")).toBe("spaced");
    expect(document.documentElement.getAttribute("data-density")).toBe(
      "spaced",
    );
  });
});
