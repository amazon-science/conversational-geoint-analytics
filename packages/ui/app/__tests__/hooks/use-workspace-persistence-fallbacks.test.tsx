/**
 * Contract under test — useWorkspacePersistence(workspaceId) fallback,
 * annotation, and artifact-hydration behaviors (complements the layout
 * hydration-gating suite in use-workspace-persistence.test.tsx):
 *
 * 1. Load: tries GET /api/workspace-state/{id}; if the API errors or returns
 *    no layout_tree, falls back to localStorage key
 *    `fangorn:workspace-state:{id}`; if that is absent/corrupt, hydrates the
 *    "analysis" preset layout.
 * 2. Load: persisted annotations are restored into useAnnotationsStore via
 *    replaceAnnotations, and that restoration itself does NOT trigger a save
 *    (skip-next-annotation-save).
 * 3. Load: persisted artifacts are hydrated — a server-side filtered query for
 *    structure=unstructured and source=roots-platform-artifacts becomes artifact stubs
 *    in useChatUIStore (type derived from mime, persisted=true). The narrowing
 *    is requested of the server, not applied in the browser after paging the
 *    workspace. API failure is non-fatal.
 * 4. Save: annotation changes after hydration persist {layout, annotations}
 *    to localStorage immediately and PUT to the API after a 300ms debounce;
 *    rapid successive changes coalesce into a single PUT with the latest
 *    payload.
 * 5. Save: annotation changes BEFORE hydration completes are not saved.
 * 6. Robustness: localStorage.setItem throwing (quota/private mode) does not
 *    prevent the debounced PUT; a failing PUT is swallowed.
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

// Boundary mock: the @fangorn/react client is a network client. Individual
// tests override the resolved value to exercise artifact hydration.
const searchDatasetObjects = jest.fn(async () => [] as unknown[]);
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      searchDatasetObjects: (...args: unknown[]) =>
        searchDatasetObjects(...(args as [])),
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

function makeAnnotation(id: string): Annotation {
  return {
    id,
    type: "marker",
    coordinates: [-122.4, 37.8],
    color: "#ff0000",
    opacity: 1,
    createdAt: "2026-01-01T00:00:00.000Z",
    source: "user",
  };
}

interface FetchScript {
  getResponse?: { ok: boolean; body: unknown } | "reject";
  getDelayMs?: number;
  putResponse?: "reject";
}

function installFetch(script: FetchScript) {
  const puts: Array<{ url: string; body: any }> = [];
  global.fetch = jest.fn(async (url: any, init?: any) => {
    if (init?.method === "PUT") {
      puts.push({ url: String(url), body: JSON.parse(init.body) });
      if (script.putResponse === "reject") throw new Error("network down");
      return { ok: true, json: async () => ({}) } as Response;
    }
    if (script.getDelayMs) {
      await new Promise((r) => setTimeout(r, script.getDelayMs));
    }
    if (script.getResponse === "reject" || !script.getResponse) {
      throw new Error("network down");
    }
    return {
      ok: script.getResponse.ok,
      json: async () => script.getResponse!.body,
    } as Response;
  }) as any;
  return puts;
}

async function hydrated() {
  await waitFor(() =>
    expect(useViewportStore.getState().layoutHydrated).toBe(true),
  );
}

describe("useWorkspacePersistence fallbacks and annotations", () => {
  beforeEach(() => {
    localStorage.clear();
    searchDatasetObjects.mockReset();
    searchDatasetObjects.mockResolvedValue([]);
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
      drawingInProgress: null,
      activeDrawMode: "select",
    });
    useChatUIStore.setState({ artifacts: [], activeArtifactId: null });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("falls back to localStorage when the API request fails", async () => {
    installFetch({ getResponse: "reject" });
    localStorage.setItem(
      "fangorn:workspace-state:ws-ls",
      JSON.stringify({ layout_tree: SAVED_LAYOUT, annotations: [] }),
    );

    renderHook(() => useWorkspacePersistence("ws-ls"));

    await hydrated();
    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
  });

  it("falls back to the preset when localStorage holds corrupt JSON", async () => {
    installFetch({ getResponse: { ok: false, body: null } });
    localStorage.setItem("fangorn:workspace-state:ws-bad", "{not json!");

    renderHook(() => useWorkspacePersistence("ws-bad"));

    await hydrated();
    expect(useViewportStore.getState().layout).toEqual(PRESET_LAYOUTS.analysis);
  });

  it("restores persisted annotations without echoing a save", async () => {
    jest.useFakeTimers();
    try {
      const saved = [makeAnnotation("a-1"), makeAnnotation("a-2")];
      const puts = installFetch({
        getResponse: {
          ok: true,
          body: { layout_tree: SAVED_LAYOUT, annotations: saved, preset_name: null },
        },
      });

      renderHook(() => useWorkspacePersistence("ws-ann"));

      await act(async () => {
        await jest.advanceTimersByTimeAsync(0);
      });
      expect(useViewportStore.getState().layoutHydrated).toBe(true);
      expect(useAnnotationsStore.getState().annotations).toEqual(saved);

      // Restoration must not write back (no localStorage entry, no PUT).
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000);
      });
      expect(puts).toHaveLength(0);
      expect(localStorage.getItem("fangorn:workspace-state:ws-ann")).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });

  it("saves annotation changes after hydration (local + debounced PUT)", async () => {
    jest.useFakeTimers();
    try {
      const puts = installFetch({
        getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
      });

      renderHook(() => useWorkspacePersistence("ws-save"));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(0);
      });
      expect(useViewportStore.getState().layoutHydrated).toBe(true);

      const first = makeAnnotation("n-1");
      act(() => {
        useAnnotationsStore.getState().addAnnotation(first);
      });

      // Immediate synchronous localStorage write with layout + annotations.
      const local = localStorage.getItem("fangorn:workspace-state:ws-save");
      expect(local).not.toBeNull();
      expect(JSON.parse(local!)).toEqual({
        layout_tree: SAVED_LAYOUT,
        annotations: [first],
      });

      // A second change inside the debounce window coalesces the PUT.
      const second = makeAnnotation("n-2");
      act(() => {
        useAnnotationsStore.getState().addAnnotation(second);
      });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000);
      });
      expect(puts).toHaveLength(1);
      expect(puts[0].url).toBe("/api/workspace-state/ws-save");
      expect(puts[0].body).toEqual({
        layout_tree: SAVED_LAYOUT,
        annotations: [first, second],
        preset_name: null,
      });
    } finally {
      jest.useRealTimers();
    }
  });

  it("does not save annotation changes made before hydration resolves", async () => {
    const puts = installFetch({
      getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
      getDelayMs: 50,
    });

    renderHook(() => useWorkspacePersistence("ws-early"));

    act(() => {
      useAnnotationsStore.getState().addAnnotation(makeAnnotation("early"));
    });

    await hydrated();
    expect(puts).toHaveLength(0);
    expect(localStorage.getItem("fangorn:workspace-state:ws-early")).toBeNull();
  });

  it("hydrates persisted artifact stubs from the workspace objects API", async () => {
    installFetch({
      getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
    });
    // structure/source narrowing is the server's job now — the browser no
    // longer pages the workspace to filter locally.
    searchDatasetObjects.mockResolvedValue([
      {
        id: "art-1",
        title: "Report",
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
    const arts = useChatUIStore.getState().artifacts;
    expect(arts[0]).toMatchObject({
      id: "art-1",
      title: "Report",
      type: "html",
      persisted: true,
      version: 1,
    });
    // Missing title falls back to the id; mime text/plain maps to code.
    expect(arts[1]).toMatchObject({
      id: "art-2",
      title: "art-2",
      type: "code",
      language: "python",
      persisted: true,
    });
    // The narrowing must actually be requested, or the server would return
    // the whole workspace and every object would become an artifact stub.
    expect(searchDatasetObjects).toHaveBeenCalledWith(
      "",
      expect.any(Number),
      { structure: "unstructured", source: "roots-platform-artifacts" },
    );
  });

  it("survives an artifacts API failure and still hydrates layout", async () => {
    installFetch({
      getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
    });
    searchDatasetObjects.mockRejectedValue(new Error("xylem down"));

    renderHook(() => useWorkspacePersistence("ws-artfail"));

    await hydrated();
    expect(useViewportStore.getState().layout).toEqual(SAVED_LAYOUT);
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
  });

  it("still PUTs when localStorage writes throw (quota exceeded)", async () => {
    jest.useFakeTimers();
    try {
      const puts = installFetch({
        getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
      });

      renderHook(() => useWorkspacePersistence("ws-quota"));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(0);
      });
      expect(useViewportStore.getState().layoutHydrated).toBe(true);

      jest
        .spyOn(Storage.prototype, "setItem")
        .mockImplementation(() => {
          throw new Error("QuotaExceededError");
        });

      const newLayout = { type: "viewport", id: "post-quota", viewport: "map" } as LayoutNode;
      act(() => {
        useViewportStore.getState().setLayout(newLayout);
      });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000);
      });
      expect(puts).toHaveLength(1);
      expect(puts[0].body.layout_tree).toEqual(newLayout);
    } finally {
      jest.useRealTimers();
    }
  });

  it("swallows PUT failures (localStorage already has the state)", async () => {
    jest.useFakeTimers();
    try {
      installFetch({
        getResponse: { ok: true, body: { layout_tree: SAVED_LAYOUT, annotations: [] } },
        putResponse: "reject",
      });

      renderHook(() => useWorkspacePersistence("ws-putfail"));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(0);
      });

      const newLayout = { type: "viewport", id: "offline", viewport: "map" } as LayoutNode;
      act(() => {
        useViewportStore.getState().setLayout(newLayout);
      });
      // Advancing past the debounce must not throw / reject unhandled.
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000);
      });

      const local = localStorage.getItem("fangorn:workspace-state:ws-putfail");
      expect(JSON.parse(local!).layout_tree).toEqual(newLayout);
    } finally {
      jest.useRealTimers();
    }
  });
});
