/**
 * Contract under test (hooks/use-open-artifact.ts):
 *
 * useOpenArtifact(objectId, setViewMode)
 *
 * - No objectId: does nothing (no store changes, no fetch, no view switch).
 * - objectId already present in the chat-ui artifact store: activates it
 *   (setActiveArtifactId) and switches the view to "detail" WITHOUT
 *   fetching from Xylem or adding a duplicate artifact.
 * - objectId not in the store: fetches metadata via
 *   client.xylem.getWorkspaceObject(objectId) and, on success, adds a
 *   persisted artifact stub { id, title (or "Untitled"), content: "",
 *   type derived from mime_type ("html" when it contains "html", else
 *   "markdown"), version: 1, persisted: true }, then activates it and
 *   switches to "detail".
 * - An uploaded PDF/PNG/JPEG blob is a "document" artifact carrying its
 *   mimeType (rendered from its bytes, not from text content).
 * - A new requestId for the same objectId re-runs it: an existing artifact is
 *   re-activated and the view returns to "detail" (the reader had gone Back to
 *   the list); an unchanged requestId does nothing.
 * - Fetch resolves to null/undefined metadata: nothing is added, the view
 *   is not switched.
 * - Fetch rejection: logged, does not throw, store untouched.
 */

import { renderHook, waitFor, act } from "@testing-library/react";
import { useOpenArtifact } from "@/hooks/use-open-artifact";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";

// Boundary mock: the Fangorn SDK client.
const mockGetWorkspaceObject = jest.fn();
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      getWorkspaceObject: (...args: unknown[]) =>
        mockGetWorkspaceObject(...args),
    },
  }),
}));

describe("useOpenArtifact", () => {
  let setViewMode: jest.Mock;

  beforeEach(() => {
    mockGetWorkspaceObject.mockReset();
    setViewMode = jest.fn();
    // Reset the real zustand store between tests.
    act(() => {
      useChatUIStore.getState().clearArtifacts();
    });
  });

  it("does nothing when objectId is undefined", async () => {
    renderHook(() => useOpenArtifact(undefined, setViewMode));

    await new Promise((r) => setTimeout(r, 0));
    expect(mockGetWorkspaceObject).not.toHaveBeenCalled();
    expect(setViewMode).not.toHaveBeenCalled();
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
    expect(useChatUIStore.getState().activeArtifactId).toBeNull();
  });

  it("activates an existing artifact without fetching or duplicating", async () => {
    act(() => {
      useChatUIStore.getState().addArtifact({
        id: "obj-1",
        title: "Existing",
        content: "body",
        type: "markdown",
        version: 3,
        persisted: true,
      });
      useChatUIStore.getState().setActiveArtifactId(null);
    });

    renderHook(() => useOpenArtifact("obj-1", setViewMode));

    await waitFor(() =>
      expect(useChatUIStore.getState().activeArtifactId).toBe("obj-1"),
    );
    expect(setViewMode).toHaveBeenCalledWith("detail");
    expect(mockGetWorkspaceObject).not.toHaveBeenCalled();
    // Still exactly one artifact, unchanged.
    const arts = useChatUIStore.getState().artifacts;
    expect(arts).toHaveLength(1);
    expect(arts[0]).toMatchObject({ title: "Existing", content: "body" });
  });

  it("fetches metadata and injects an html artifact for html mime types", async () => {
    mockGetWorkspaceObject.mockResolvedValueOnce({
      title: "My Report",
      mime_type: "text/html",
    });

    renderHook(() => useOpenArtifact("obj-html", setViewMode));

    await waitFor(() =>
      expect(useChatUIStore.getState().artifacts).toHaveLength(1),
    );
    expect(mockGetWorkspaceObject).toHaveBeenCalledWith("obj-html");
    expect(useChatUIStore.getState().artifacts[0]).toEqual({
      id: "obj-html",
      title: "My Report",
      content: "",
      type: "html",
      version: 1,
      persisted: true,
    });
    expect(useChatUIStore.getState().activeArtifactId).toBe("obj-html");
    expect(setViewMode).toHaveBeenCalledWith("detail");
  });

  it("defaults to markdown type and 'Untitled' title when metadata lacks them", async () => {
    mockGetWorkspaceObject.mockResolvedValueOnce({
      title: "",
      mime_type: "text/markdown",
    });

    renderHook(() => useOpenArtifact("obj-md", setViewMode));

    await waitFor(() =>
      expect(useChatUIStore.getState().artifacts).toHaveLength(1),
    );
    expect(useChatUIStore.getState().artifacts[0]).toMatchObject({
      id: "obj-md",
      title: "Untitled",
      type: "markdown",
    });
  });

  it("treats a missing mime_type on an unstructured object as markdown", async () => {
    mockGetWorkspaceObject.mockResolvedValueOnce({
      title: "No Mime",
      structure: "unstructured",
    });

    renderHook(() => useOpenArtifact("obj-nomime", setViewMode));

    await waitFor(() =>
      expect(useChatUIStore.getState().artifacts).toHaveLength(1),
    );
    expect(useChatUIStore.getState().artifacts[0].type).toBe("markdown");
  });

  it("refuses to inject a structured dataset as an artifact", async () => {
    // Regression: a parquet dataset ("Active Hurricanes") reaching this
    // hook was coerced to a markdown artifact and rendered as garbage.
    // Structured objects are datasets — they belong to the explorer, not
    // the artifacts pane.
    const warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {});
    mockGetWorkspaceObject.mockResolvedValueOnce({
      title: "Active Hurricanes",
      structure: "structured",
      mime_type: "application/vnd.apache.parquet",
    });

    renderHook(() => useOpenArtifact("cedar-fc074ae00981", setViewMode));

    await waitFor(() => expect(mockGetWorkspaceObject).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
    expect(setViewMode).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalled();
    warnSpy.mockRestore();
  });

  it("refuses non-artifact mime types even on unstructured objects", async () => {
    const warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {});
    mockGetWorkspaceObject.mockResolvedValueOnce({
      title: "GeoTIFF blob",
      structure: "blob",
      mime_type: "image/tiff",
    });

    renderHook(() => useOpenArtifact("obj-tiff", setViewMode));

    await waitFor(() => expect(mockGetWorkspaceObject).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
    warnSpy.mockRestore();
  });

  it.each(["application/pdf", "image/png", "image/jpeg"])(
    "opens an uploaded %s blob as a document artifact",
    async (mime) => {
      mockGetWorkspaceObject.mockResolvedValueOnce({
        title: "Q3 Report",
        structure: "blob",
        mime_type: mime,
      });

      renderHook(() => useOpenArtifact("obj-doc", setViewMode));

      await waitFor(() => expect(setViewMode).toHaveBeenCalledWith("detail"));
      expect(useChatUIStore.getState().artifacts).toEqual([
        {
          id: "obj-doc",
          title: "Q3 Report",
          content: "",
          type: "document",
          mimeType: mime,
          version: 1,
          persisted: true,
        },
      ]);
      expect(useChatUIStore.getState().activeArtifactId).toBe("obj-doc");
    },
  );

  describe("a new requestId for the same objectId", () => {
    const seedExisting = () =>
      act(() => {
        useChatUIStore.getState().addArtifact({
          id: "obj-1",
          title: "Existing",
          content: "body",
          type: "markdown",
          version: 1,
          persisted: true,
        });
      });

    it("re-activates it and returns to the detail view (Back to the list, then open again)", async () => {
      seedExisting();
      const { rerender } = renderHook(
        ({ requestId }) => useOpenArtifact("obj-1", setViewMode, requestId),
        { initialProps: { requestId: "r1" } },
      );
      await waitFor(() => expect(setViewMode).toHaveBeenCalledTimes(1));
      act(() => useChatUIStore.getState().setActiveArtifactId(null));

      rerender({ requestId: "r2" });

      await waitFor(() => expect(setViewMode).toHaveBeenCalledTimes(2));
      expect(setViewMode).toHaveBeenLastCalledWith("detail");
      expect(useChatUIStore.getState().activeArtifactId).toBe("obj-1");
      expect(mockGetWorkspaceObject).not.toHaveBeenCalled();
    });

    it("does nothing when the requestId is unchanged", async () => {
      seedExisting();
      const { rerender } = renderHook(
        ({ requestId }) => useOpenArtifact("obj-1", setViewMode, requestId),
        { initialProps: { requestId: "r1" } },
      );
      await waitFor(() => expect(setViewMode).toHaveBeenCalledTimes(1));

      rerender({ requestId: "r1" });
      await new Promise((r) => setTimeout(r, 0));

      expect(setViewMode).toHaveBeenCalledTimes(1);
    });
  });

  it("does nothing when the fetch resolves to no metadata", async () => {
    mockGetWorkspaceObject.mockResolvedValueOnce(null);

    renderHook(() => useOpenArtifact("obj-missing", setViewMode));

    await waitFor(() => expect(mockGetWorkspaceObject).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
    expect(useChatUIStore.getState().activeArtifactId).toBeNull();
    expect(setViewMode).not.toHaveBeenCalled();
  });

  it("logs and swallows fetch errors without touching the store", async () => {
    const errorSpy = jest
      .spyOn(console, "error")
      .mockImplementation(() => {});
    mockGetWorkspaceObject.mockRejectedValueOnce(new Error("boom"));

    renderHook(() => useOpenArtifact("obj-err", setViewMode));

    await waitFor(() => expect(errorSpy).toHaveBeenCalled());
    expect(String(errorSpy.mock.calls[0][0])).toContain(
      "Failed to load artifact",
    );
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
    expect(setViewMode).not.toHaveBeenCalled();
    errorSpy.mockRestore();
  });
});
