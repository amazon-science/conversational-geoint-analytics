/**
 * Contract for openDocumentInArtifacts (lib/viewports/open-document.ts):
 *
 * - With no artifacts pane open, splits one beside the originating viewport
 *   (horizontal) carrying the request as viewport state.
 * - With one open, updates that pane's state instead of stacking another, and
 *   clears carry-over from an earlier request (citationId, old row set).
 */
import { openDocumentInArtifacts } from "@/lib/viewports/open-document";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

const table = { type: "viewport", id: "vp-table", viewport: "data-table" };

function seed(children: unknown[]) {
  useViewportStore.setState({
    layout: {
      type: "split",
      id: "root",
      direction: "horizontal",
      ratio: 0.5,
      children,
    } as unknown as LayoutNode,
    layoutHydrated: true,
  });
}

describe("openDocumentInArtifacts", () => {
  it("splits an artifacts pane when none is open", () => {
    seed([table, { type: "viewport", id: "vp-chat", viewport: "chat" }]);
    const splitViewportAs = jest.spyOn(useViewportStore.getState(), "splitViewportAs");
    useViewportStore.setState({ splitViewportAs });

    openDocumentInArtifacts("vp-table", {
      documentId: "doc-1",
      page: 3,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
    });

    expect(splitViewportAs).toHaveBeenCalledWith("vp-table", "horizontal", "artifacts", {
      objectId: "doc-1",
      page: 3,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      citationId: undefined,
      requestId: expect.any(String),
      syncSelection: false,
    });
  });

  it("reuses an open pane and drops stale keys", () => {
    seed([
      table,
      {
        type: "viewport",
        id: "vp-art",
        viewport: "artifacts",
        state: { objectId: "old", citationId: "c9", blockRowIds: ["row-0", "row-1"] },
      },
    ]);

    openDocumentInArtifacts("vp-table", { documentId: "doc-1", page: 5 });

    const layout = useViewportStore.getState().layout as unknown as {
      children: { id: string; state?: Record<string, unknown> }[];
    };
    const pane = layout.children.find((c) => c.id === "vp-art")!;
    expect(layout.children).toHaveLength(2);
    expect(pane.state).toMatchObject({
      objectId: "doc-1",
      page: 5,
      citationId: undefined,
      blockRowIds: undefined,
      blocksDatasetId: undefined,
    });
  });

  describe("request identity", () => {
    const paneState = () => {
      const layout = useViewportStore.getState().layout as unknown as {
        children: { id: string; state?: Record<string, unknown> }[];
      };
      return layout.children.find((c) => c.id === "vp-art")!.state!;
    };

    it("stamps each request with a requestId", () => {
      seed([table, { type: "viewport", id: "vp-art", viewport: "artifacts" }]);

      openDocumentInArtifacts("vp-table", { documentId: "doc-1", page: 7 });

      expect(paneState().requestId).toEqual(expect.any(String));
      expect(paneState().requestId).not.toBe("");
    });

    it("gives an identical request a NEW id, so re-opening the same target is a new request", () => {
      seed([table, { type: "viewport", id: "vp-art", viewport: "artifacts" }]);
      const request = { documentId: "doc-1", page: 7, blocksDatasetId: "ds-1", blockRowIds: ["row-2"] };

      openDocumentInArtifacts("vp-table", request);
      const first = paneState().requestId;
      openDocumentInArtifacts("vp-table", request);
      const second = paneState().requestId;

      expect(second).not.toBe(first);
      // Nothing else differs, which is exactly why the id is needed.
      expect({ ...paneState(), requestId: undefined }).toMatchObject({
        objectId: "doc-1",
        page: 7,
        blockRowIds: ["row-2"],
      });
    });

    it("carries the id into a newly split pane too", () => {
      seed([table, { type: "viewport", id: "vp-chat", viewport: "chat" }]);
      const splitViewportAs = jest.spyOn(useViewportStore.getState(), "splitViewportAs");
      useViewportStore.setState({ splitViewportAs });

      openDocumentInArtifacts("vp-table", { documentId: "doc-1" });

      expect(splitViewportAs).toHaveBeenCalledWith(
        "vp-table",
        "horizontal",
        "artifacts",
        expect.objectContaining({ requestId: expect.any(String) }),
      );
    });
  });

  describe("selection sync", () => {
    const paneState = () => {
      const layout = useViewportStore.getState().layout as unknown as {
        children: { id: string; state?: Record<string, unknown> }[];
      };
      return layout.children.find((c) => c.id === "vp-art")!.state!;
    };
    const open = (syncSelection?: boolean) => {
      seed([table, { type: "viewport", id: "vp-art", viewport: "artifacts" }]);
      openDocumentInArtifacts("vp-table", {
        documentId: "doc-1",
        blocksDatasetId: "ds-1",
        blockRowIds: ["row-2"],
        ...(syncSelection === undefined ? {} : { syncSelection }),
      });
    };

    it("passes syncSelection through when the explorer shows the geometry table itself", () => {
      open(true);
      expect(paneState().syncSelection).toBe(true);
    });

    it("is off unless asked for, and a stale true from an earlier request does not linger", () => {
      open(true);
      openDocumentInArtifacts("vp-table", {
        documentId: "doc-1",
        blocksDatasetId: "chunks",
        blockRowIds: ["row-2"],
      });
      expect(paneState().syncSelection).toBe(false);
    });
  });

  describe("state left by the agent's open_document, and the reverse", () => {
    const pane = () => {
      const layout = useViewportStore.getState().layout as unknown as {
        children: { id: string; state?: Record<string, unknown> }[];
      };
      return layout.children.find((c) => c.id === "vp-art")!.state!;
    };
    const seedPane = () =>
      seed([table, { type: "viewport", id: "vp-art", viewport: "artifacts" }]);

    it("an explorer row open drops the agent's block_ids, so only the clicked row is outlined", () => {
      seedPane();
      handleUIAction({
        action: "open_document",
        params: { document_id: "doc-1", dataset_id: "chunks-1", block_ids: ["b1", "b2"] },
      });
      expect(pane().blockIds).toEqual(["b1", "b2"]);

      openDocumentInArtifacts("vp-table", {
        documentId: "doc-1",
        page: 7,
        blocksDatasetId: "ds-1",
        blockRowIds: ["row-2"],
        syncSelection: true,
      });

      // A stale block_id here would be outlined beside the clicked row, and could
      // become the emphasised box: the analyst would be shown the wrong source.
      expect(pane().blockIds).toBeUndefined();
      expect(pane()).toMatchObject({ blockRowIds: ["row-2"], blocksDatasetId: "ds-1" });
    });

    it("the agent's open drops an explorer request's rows and selection sync", () => {
      seedPane();
      openDocumentInArtifacts("vp-table", {
        documentId: "doc-1",
        blocksDatasetId: "ds-1",
        blockRowIds: ["row-2"],
        syncSelection: true,
      });

      handleUIAction({
        action: "open_document",
        params: { document_id: "doc-1", dataset_id: "chunks-1", block_ids: ["b1"] },
      });

      expect(pane().blockRowIds).toBeUndefined();
      expect(pane().syncSelection).toBe(false);
      expect(pane()).toMatchObject({ blockIds: ["b1"], blocksDatasetId: "chunks-1" });
    });

    it("carries blockIds through when asked", () => {
      seedPane();

      openDocumentInArtifacts("vp-table", {
        documentId: "doc-1",
        blocksDatasetId: "chunks-1",
        blockIds: ["b1"],
      });

      expect(pane().blockIds).toEqual(["b1"]);
    });

    it("works without a source viewport once a pane exists (the agent path)", () => {
      seedPane();

      openDocumentInArtifacts(null, { documentId: "doc-1", page: 3 });

      expect(pane()).toMatchObject({ objectId: "doc-1", page: 3 });
    });
  });
});

