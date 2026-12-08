/**
 * Contract for hooks/use-workspace-persistence.ts (restore/save paths not
 * covered by the layout-poisoning regression suite):
 *
 * - On entry, the hook loads state from the remote API; if the API is
 *   unreachable or returns no layout, it falls back to
 *   localStorage["fangorn:workspace-state:<wsId>"]. Corrupt localStorage is
 *   treated as absent (falls back to the analysis preset).
 * - Restored annotations replace the annotations store WITHOUT triggering a
 *   save echo.
 * - After load, persisted artifacts are hydrated: workspace objects with
 *   structure "unstructured" and source "roots-platform-artifacts" are upserted into
 *   the chat-ui artifact store as stubs (persisted, version 1, type derived
 *   from mime_type). Other objects are ignored. Artifact API failure is
 *   non-fatal.
 * - User annotation changes after hydration save the full workspace state:
 *   synchronously to localStorage and via a debounced PUT to
 *   /api/workspace-state/<wsId>. Annotation changes before hydration do not
 *   save.
 * - Rapid consecutive changes within the debounce window coalesce into a
 *   single PUT carrying the latest state.
 * - localStorage write failures and PUT failures are swallowed (localStorage
 *   remains the fallback for the latter).
 */

import { renderHook, act, waitFor } from "@testing-library/react";
import { useWorkspacePersistence } from "@/hooks/use-workspace-persistence";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useAnnotationsStore, type Annotation } from "@/lib/store/annotations-slice";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { LayoutNode } from "@/lib/types/viewport-types";

jest.mock("jose", () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock("@/lib/api/client", () => ({
  getHeaders: jest.fn(async () => ({ "Content-Type": "application/json" })),
}));

const mockSearchDatasetObjects = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      searchDatasetObjects: (...args: unknown[]) =>
        mockSearchDatasetObjects(...args),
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

const ANNOTATION: Annotation = {
  id: "ann-1",
  type: "marker",
  coordinates: [-122.4, 37.8],
  color: "#ff0000",
  opacity: 1,
  createdAt: "2026-01-01T00:00:00Z",
  source: "user",
};

/** GET fails at network level; PUTs are recorded. */
function mockFetchApiDown() {
  const puts: Array<{ url: string; body: any }> = [];
  global.fetch = jest.fn(async (url: any, init?: any) => {
    if (init?.method === "PUT") {
      puts.push({ url: String(url), body: JSON.parse(init.body) });
      return { ok: true, json: async () => ({}) } as Response;
    }
    throw new Error("api down");
  }) as any;
  return puts;
}

function mockFetchApiState(state: unknown) {
  const puts: Array<{ url: string; body: any }> = [];
  global.fetch = jest.fn(async (url: any, init?: any) => {
    if (init?.method === "PUT") {
      puts.push({ url: String(url), body: JSON.parse(init.body) });
      return { ok: true, json: async () => ({}) } as Response;
    }
    return { ok: state !== null, json: async () => state } as Response;
  }) as any;
  return puts;
}

async function hydrated() {
  await waitFor(() =>
    expect(useViewportStore.getState().layoutHydrated).toBe(true),
  );
}

describe("useWorkspacePersistence restore & save paths", () => {
  beforeEach(() => {
    localStorage.clear();
    mockSearchDatasetObjects.mockReset();
    mockSearchDatasetObjects.mockResolvedValue([]);
    useViewportStore.setState({
      layout: { type: "viewport", id: "default", viewport: "chat" } as LayoutNode,
      layoutHydrated: false,
      activeViewportId: null,
      maximizedViewportId: null,
      floatingViewport: null,
    });
    useAnnotationsStore.setState({
      annotations: [],
      selectedAnnotationId: null,
    });
    useChatUIStore.setState({ artifacts: [], activeArtifactId: null });
  });

  afterEach(() => {
    jest.restoreAllMocks();
    jest.useRealTimers();
  });

  it("falls back to localStorage when the API is down and restores annotations without echoing a save", async () => {
    localStorage.setItem(
      "fangorn:workspace-state:ws-local",
      JSON.stringify({ layout_tree: SAVED_LAYOUT, annotations: [ANNOTATION] }),
    );
    const puts = mockFetchApiDown();

    renderHook(() => useWorkspacePersistence("ws-local"));
    await hydrated();

    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
    expect(useAnnotationsStore.getState().annotations).toEqual([ANNOTATION]);

    // Restoring annotations must not write anything back.
    await new Promise((r) => setTimeout(r, 400));
    expect(puts).toHaveLength(0);
  });

  it("treats corrupt localStorage as absent and falls back to the preset", async () => {
    localStorage.setItem("fangorn:workspace-state:ws-bad", "{not json");
    mockFetchApiDown();

    renderHook(() => useWorkspacePersistence("ws-bad"));
    await hydrated();

    expect(useViewportStore.getState().layout).toEqual(PRESET_LAYOUTS.analysis);
  });

  it("asks the server for unstructured roots-platform-artifacts objects and stubs them", async () => {
    mockFetchApiState({ layout_tree: SAVED_LAYOUT, annotations: [] });
    // The filter is applied server-side now: fetching the workspace to filter
    // in the browser meant paging thousands of objects to find a handful of
    // artifacts. The mock therefore returns what a filtered query returns.
    mockSearchDatasetObjects.mockResolvedValue([
      {
        id: "art-1",
        title: "My Report",
        structure: "unstructured",
        source: "roots-platform-artifacts",
        mime_type: "text/html",
        language: null,
      },
      {
        id: "art-2",
        title: null,
        structure: "unstructured",
        source: "roots-platform-artifacts",
        mime_type: "text/plain",
        language: "python",
      },
    ]);

    renderHook(() => useWorkspacePersistence("ws-art"));

    await waitFor(() =>
      expect(useChatUIStore.getState().artifacts).toHaveLength(2),
    );
    const artifacts = useChatUIStore.getState().artifacts;
    expect(artifacts).toEqual([
      {
        id: "art-1",
        title: "My Report",
        content: "",
        type: "html",
        language: undefined,
        version: 1,
        persisted: true,
      },
      {
        id: "art-2",
        title: "art-2",
        content: "",
        type: "code",
        language: "python",
        version: 1,
        persisted: true,
      },
    ]);
    // Bounded and filtered at the source — never a whole-workspace walk.
    expect(mockSearchDatasetObjects).toHaveBeenCalledWith(
      "",
      expect.any(Number),
      { structure: "unstructured", source: "roots-platform-artifacts" },
    );
  });

  it("survives an artifacts API failure", async () => {
    mockFetchApiState({ layout_tree: SAVED_LAYOUT, annotations: [] });
    mockSearchDatasetObjects.mockRejectedValue(new Error("xylem down"));

    renderHook(() => useWorkspacePersistence("ws-artfail"));
    await hydrated();

    // Layout hydrated fine; no artifacts, no crash.
    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
    expect(useChatUIStore.getState().artifacts).toEqual([]);
  });

  it("saves annotation changes made after hydration (localStorage now, PUT after debounce)", async () => {
    const puts = mockFetchApiState({ layout_tree: SAVED_LAYOUT, annotations: [] });

    renderHook(() => useWorkspacePersistence("ws-ann"));
    await hydrated();

    jest.useFakeTimers();
    act(() => {
      useAnnotationsStore.getState().addAnnotation(ANNOTATION);
    });

    // Immediate synchronous localStorage write with the full state.
    const local = localStorage.getItem("fangorn:workspace-state:ws-ann");
    expect(local).not.toBeNull();
    expect(JSON.parse(local!)).toEqual({
      layout_tree: SAVED_LAYOUT,
      annotations: [ANNOTATION],
    });

    await act(async () => {
      await jest.advanceTimersByTimeAsync(400);
    });
    expect(puts).toHaveLength(1);
    expect(puts[0].url).toContain("/api/workspace-state/ws-ann");
    expect(puts[0].body).toEqual({
      layout_tree: SAVED_LAYOUT,
      annotations: [ANNOTATION],
      preset_name: null,
    });
  });

  it("does not save annotation changes that land before hydration completes", async () => {
    // GET hangs forever, so hydration never resolves.
    global.fetch = jest.fn(
      (url: any, init?: any) =>
        init?.method === "PUT"
          ? Promise.resolve({ ok: true, json: async () => ({}) } as Response)
          : new Promise(() => {}),
    ) as any;

    renderHook(() => useWorkspacePersistence("ws-early"));

    act(() => {
      useAnnotationsStore.getState().addAnnotation(ANNOTATION);
    });

    await new Promise((r) => setTimeout(r, 350));
    expect(localStorage.getItem("fangorn:workspace-state:ws-early")).toBeNull();
  });

  it("coalesces rapid changes into a single PUT with the latest state", async () => {
    const puts = mockFetchApiState({ layout_tree: SAVED_LAYOUT, annotations: [] });

    renderHook(() => useWorkspacePersistence("ws-burst"));
    await hydrated();

    jest.useFakeTimers();
    const second: Annotation = { ...ANNOTATION, id: "ann-2" };
    act(() => {
      useAnnotationsStore.getState().addAnnotation(ANNOTATION);
    });
    await act(async () => {
      await jest.advanceTimersByTimeAsync(100); // inside the debounce window
    });
    act(() => {
      useAnnotationsStore.getState().addAnnotation(second);
    });
    await act(async () => {
      await jest.advanceTimersByTimeAsync(500);
    });

    expect(puts).toHaveLength(1);
    expect(puts[0].body.annotations).toEqual([ANNOTATION, second]);
  });

  it("swallows localStorage write failures and still PUTs to the API", async () => {
    const puts = mockFetchApiState({ layout_tree: SAVED_LAYOUT, annotations: [] });

    renderHook(() => useWorkspacePersistence("ws-quota"));
    await hydrated();

    jest.useFakeTimers();
    const setItem = jest
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("QuotaExceededError");
      });

    act(() => {
      useAnnotationsStore.getState().addAnnotation(ANNOTATION);
    });
    await act(async () => {
      await jest.advanceTimersByTimeAsync(400);
    });

    setItem.mockRestore();
    expect(puts).toHaveLength(1);
    expect(puts[0].body.annotations).toEqual([ANNOTATION]);
  });

  it("swallows PUT failures — localStorage still holds the state", async () => {
    global.fetch = jest.fn(async (url: any, init?: any) => {
      if (init?.method === "PUT") throw new Error("api down");
      return {
        ok: true,
        json: async () => ({ layout_tree: SAVED_LAYOUT, annotations: [] }),
      } as Response;
    }) as any;

    renderHook(() => useWorkspacePersistence("ws-putfail"));
    await hydrated();

    jest.useFakeTimers();
    act(() => {
      useAnnotationsStore.getState().addAnnotation(ANNOTATION);
    });
    await act(async () => {
      await jest.advanceTimersByTimeAsync(400);
    });

    const local = localStorage.getItem("fangorn:workspace-state:ws-putfail");
    expect(JSON.parse(local!).annotations).toEqual([ANNOTATION]);
  });
});
