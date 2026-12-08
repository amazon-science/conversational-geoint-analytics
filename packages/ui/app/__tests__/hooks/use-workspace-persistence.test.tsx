/**
 * Layout-poisoning regression tests for useWorkspacePersistence.
 *
 * The historical bug: the save subscription was live from mount while the
 * persisted layout loaded asynchronously, so any layout mutation during the
 * load window persisted the default (or the previous workspace's) tree under
 * the new workspace's key — permanently poisoning it. Saves must be gated
 * until hydration resolves for the current workspace.
 */

import { renderHook, act, waitFor } from "@testing-library/react";
import { useWorkspacePersistence } from "@/hooks/use-workspace-persistence";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { LayoutNode } from "@/lib/types/viewport-types";

jest.mock("jose", () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock("@/lib/api/client", () => ({
  getHeaders: jest.fn(async () => ({ "Content-Type": "application/json" })),
}));

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      // Keep artifact hydration inert for these tests.
      searchDatasetObjects: jest.fn(async () => []),
    },
  }),
}));

const SAVED_LAYOUT: LayoutNode = {
  type: "split",
  id: "s-saved",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    { type: "viewport", id: "v-map", viewport: "map" },
    { type: "viewport", id: "v-chat", viewport: "chat" },
  ],
} as LayoutNode;

function mockFetchWithDelayedState(
  state: { layout_tree: LayoutNode } | null,
  delayMs = 0,
) {
  const puts: Array<{ url: string; body: any }> = [];
  global.fetch = jest.fn(async (url: any, init?: any) => {
    if (init?.method === "PUT") {
      puts.push({ url: String(url), body: JSON.parse(init.body) });
      return { ok: true, json: async () => ({}) } as Response;
    }
    if (delayMs) await new Promise((r) => setTimeout(r, delayMs));
    return {
      ok: state !== null,
      json: async () => state,
    } as Response;
  }) as any;
  return puts;
}

describe("useWorkspacePersistence layout hydration", () => {
  beforeEach(() => {
    localStorage.clear();
    useViewportStore.setState({
      layout: { type: "viewport", id: "default", viewport: "chat" } as LayoutNode,
      layoutHydrated: false,
      activeViewportId: null,
      maximizedViewportId: null,
      floatingViewport: null,
    });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("hydrates the persisted layout and lifts the gate", async () => {
    mockFetchWithDelayedState({ layout_tree: SAVED_LAYOUT });

    renderHook(() => useWorkspacePersistence("ws-1"));

    await waitFor(() =>
      expect(useViewportStore.getState().layoutHydrated).toBe(true),
    );
    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
  });

  it("falls back to the analysis preset when nothing is persisted", async () => {
    mockFetchWithDelayedState(null);

    renderHook(() => useWorkspacePersistence("ws-empty"));

    await waitFor(() =>
      expect(useViewportStore.getState().layoutHydrated).toBe(true),
    );
    expect(useViewportStore.getState().layout).toEqual(
      PRESET_LAYOUTS.analysis,
    );
  });

  it("does not save a layout mutated during the load window", async () => {
    const puts = mockFetchWithDelayedState(
      { layout_tree: SAVED_LAYOUT },
      50,
    );

    renderHook(() => useWorkspacePersistence("ws-1"));

    // Mutation lands while the GET is still pending (the poisoning window).
    act(() => {
      useViewportStore.getState().setLayout({
        type: "viewport",
        id: "poisoned",
        viewport: "chat",
      } as LayoutNode);
    });

    await waitFor(() =>
      expect(useViewportStore.getState().layoutHydrated).toBe(true),
    );

    // Nothing was written during the window — neither backend nor local.
    expect(puts).toHaveLength(0);
    expect(localStorage.getItem("fangorn:workspace-state:ws-1")).toBeNull();
    // And the loaded layout won over the poisoned mutation.
    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
  });

  it("saves layout changes made after hydration", async () => {
    jest.useFakeTimers();
    try {
      const puts = mockFetchWithDelayedState({ layout_tree: SAVED_LAYOUT });

      renderHook(() => useWorkspacePersistence("ws-1"));

      await act(async () => {
        await jest.advanceTimersByTimeAsync(0);
      });
      expect(useViewportStore.getState().layoutHydrated).toBe(true);

      const newLayout: LayoutNode = {
        type: "viewport",
        id: "after",
        viewport: "map",
      } as LayoutNode;
      act(() => {
        useViewportStore.getState().setLayout(newLayout);
      });

      // Synchronous localStorage write happens immediately.
      const local = localStorage.getItem("fangorn:workspace-state:ws-1");
      expect(local).not.toBeNull();
      expect(JSON.parse(local!).layout_tree).toEqual(newLayout);

      // Debounced PUT fires after the debounce window.
      await act(async () => {
        await jest.advanceTimersByTimeAsync(400);
      });
      expect(puts).toHaveLength(1);
      expect(puts[0].body.layout_tree).toEqual(newLayout);
    } finally {
      jest.useRealTimers();
    }
  });

  it("re-gates when switching workspaces so A's layout can't leak into B", async () => {
    mockFetchWithDelayedState({ layout_tree: SAVED_LAYOUT });

    const { rerender } = renderHook(
      ({ ws }: { ws: string }) => useWorkspacePersistence(ws),
      { initialProps: { ws: "ws-a" } },
    );

    await waitFor(() =>
      expect(useViewportStore.getState().layoutHydrated).toBe(true),
    );

    // Switch to workspace B: gate must drop synchronously, and the visible
    // layout must reset so A's tree is not savable under B's key.
    const puts = mockFetchWithDelayedState(null, 50);
    rerender({ ws: "ws-b" });

    expect(useViewportStore.getState().layoutHydrated).toBe(false);
    expect(useViewportStore.getState().layout.id).toBe("default");

    await waitFor(() =>
      expect(useViewportStore.getState().layoutHydrated).toBe(true),
    );
    // B fell back to the preset; nothing was saved under B's key meanwhile.
    expect(useViewportStore.getState().layout).toEqual(
      PRESET_LAYOUTS.analysis,
    );
    expect(puts).toHaveLength(0);
    expect(localStorage.getItem("fangorn:workspace-state:ws-b")).toBeNull();
  });
});
