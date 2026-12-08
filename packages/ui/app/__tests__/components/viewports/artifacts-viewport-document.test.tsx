/**
 * ArtifactsViewport — source documents (type "document"):
 *
 * - A persisted PDF/image artifact renders through DocumentArtifactView with
 *   the artifact's id, mime type and title, NOT through the text renderers,
 *   and never asks Xylem for text content (it would only earn a 415).
 * - The Edit and Copy header actions are not offered (there is no text body).
 * - state.citationId / state.page are handed to the document view so whatever
 *   opens the viewport (a citation chip, the Sources tab) lands on the cited
 *   page with the boxes drawn.
 * - state.blocksDatasetId / state.blockRowIds (the extracted-text table and the
 *   rows to outline) are handed to the document view, and so is exactly what
 *   openDocumentInArtifacts writes: the producer and consumer name these keys
 *   independently, so a typo on either side would open the document with no boxes.
 * - A new state.requestId for the same document returns the pane to it after
 *   Back to the list (the objectId alone does not change), and is handed on to
 *   the document view so it can reset.
 * - The Sources (lineage) panel still shows for a persisted document.
 */
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@testing-library/jest-dom";

const mockGetDocumentContent = jest.fn();
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      getDocumentContent: (...a: unknown[]) => mockGetDocumentContent(...a),
      getWorkspaceObject: jest.fn(),
      getDatasetLineage: jest.fn().mockResolvedValue({ root_id: "d", nodes: [], edges: [] }),
    },
  }),
}));

const mockDocView = jest.fn();
jest.mock("@/components/viewports/document/document-artifact-view", () => ({
  DocumentArtifactView: (props: Record<string, unknown>) => {
    mockDocView(props);
    return <div data-testid="document-view" />;
  },
}));

jest.mock("marked", () => ({ marked: { parse: (s: string) => s } }));

import { ArtifactsViewport } from "@/components/viewports/artifacts-viewport";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { openDocumentInArtifacts } from "@/lib/viewports/open-document";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

beforeAll(() => {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = ResizeObserverStub;
});

function open(state?: Record<string, unknown>) {
  useChatUIStore.setState({
    artifacts: [
      {
        id: "doc-1",
        title: "Q3 Report.pdf",
        content: "",
        type: "document",
        mimeType: "application/pdf",
        version: 1,
        persisted: true,
      },
    ],
    activeArtifactId: "doc-1",
  });
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <ArtifactsViewport id="vp" state={state} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("ArtifactsViewport with a source document", () => {
  it("renders the document view and never fetches text content", () => {
    open();

    expect(screen.getByTestId("document-view")).toBeInTheDocument();
    expect(mockDocView).toHaveBeenLastCalledWith({
      documentId: "doc-1",
      mimeType: "application/pdf",
      title: "Q3 Report.pdf",
      citationId: undefined,
      page: undefined,
    });
    expect(mockGetDocumentContent).not.toHaveBeenCalled();
  });

  it("offers no Edit or Copy action", () => {
    open();

    expect(screen.queryByText("Edit")).not.toBeInTheDocument();
    expect(screen.queryByTestId("lucide-copy")).not.toBeInTheDocument();
  });

  it("hands the requested citation and page to the document view", () => {
    open({ citationId: "cit-3", page: 4 });

    expect(mockDocView).toHaveBeenLastCalledWith(
      expect.objectContaining({ citationId: "cit-3", page: 4 }),
    );
  });

  it("hands the extracted-text table and rows to the document view", () => {
    open({ blocksDatasetId: "ds-1", blockRowIds: ["row-2"] });

    expect(mockDocView).toHaveBeenLastCalledWith(
      expect.objectContaining({ blocksDatasetId: "ds-1", blockRowIds: ["row-2"] }),
    );
  });

  it("hands syncSelection to the document view, and leaves it unset otherwise", () => {
    open({ blocksDatasetId: "ds-1", blockRowIds: ["row-2"], syncSelection: true });
    expect(mockDocView).toHaveBeenLastCalledWith(
      expect.objectContaining({ syncSelection: true }),
    );

    open({ blocksDatasetId: "chunks", blockRowIds: ["row-2"] });
    expect(mockDocView.mock.calls.at(-1)![0].syncSelection).toBeUndefined();
  });

  it("draws nothing extra when no table or rows are requested", () => {
    open({ citationId: "cit-3" });

    const props = mockDocView.mock.calls.at(-1)![0];
    expect(props.blocksDatasetId).toBeUndefined();
    expect(props.blockRowIds).toBeUndefined();
  });

  it("receives, end to end, exactly what openDocumentInArtifacts wrote", () => {
    // The producer and the consumer name these keys independently; a typo on
    // either side would open the document with no boxes while a test of each
    // half in isolation stayed green. Feed the viewport the REAL producer's state.
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "vp-table", viewport: "data-table" },
          { type: "viewport", id: "vp-art", viewport: "artifacts" },
        ],
      } as unknown as LayoutNode,
      layoutHydrated: true,
    });
    openDocumentInArtifacts("vp-table", {
      documentId: "doc-1",
      page: 7,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
    });
    const layout = useViewportStore.getState().layout as unknown as {
      children: { id: string; state?: Record<string, unknown> }[];
    };
    const written = layout.children.find((c) => c.id === "vp-art")!.state!;

    open(written);

    expect(mockDocView).toHaveBeenLastCalledWith({
      documentId: "doc-1",
      mimeType: "application/pdf",
      title: "Q3 Report.pdf",
      citationId: undefined,
      page: 7,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
      requestId: written.requestId,
    });
  });

  it("hands the agent's block_id values to the document view", () => {
    open({ blocksDatasetId: "chunks-1", blockIds: ["b1", "b2"] });

    expect(mockDocView).toHaveBeenLastCalledWith(
      expect.objectContaining({ blocksDatasetId: "chunks-1", blockIds: ["b1", "b2"] }),
    );
  });

  it("receives, end to end, exactly what the agent's open_document action wrote", () => {
    // The handler (producer) and the viewport (consumer) name these keys
    // independently, as with the explorer's opener; feed the viewport the REAL
    // handler's state so a typo on either side fails.
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "vp-chat", viewport: "chat" },
          { type: "viewport", id: "vp-art", viewport: "artifacts" },
        ],
      } as unknown as LayoutNode,
      layoutHydrated: true,
    });
    handleUIAction({
      action: "open_document",
      params: { document_id: "doc-1", page: 7, dataset_id: "chunks-1", block_ids: ["b1"] },
    });
    const layout = useViewportStore.getState().layout as unknown as {
      children: { id: string; state?: Record<string, unknown> }[];
    };
    const written = layout.children.find((c) => c.id === "vp-art")!.state!;

    open(written);

    expect(mockDocView).toHaveBeenLastCalledWith({
      documentId: "doc-1",
      mimeType: "application/pdf",
      title: "Q3 Report.pdf",
      citationId: undefined,
      page: 7,
      blocksDatasetId: "chunks-1",
      blockRowIds: undefined,
      blockIds: ["b1"],
      syncSelection: false,
      requestId: written.requestId,
    });
    expect(written.requestId).toEqual(expect.any(String));
  });

  it("after the agent opens a document, an explorer row open outlines only that row", () => {
    // The reported bug: blockIds from the agent's open survived the explorer's
    // opener, so the clicked row AND the agent's old blocks were outlined and the
    // wrong one could be emphasised. Run both writers in order, then render what
    // the pane now holds.
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "vp-table", viewport: "data-table" },
          { type: "viewport", id: "vp-art", viewport: "artifacts" },
        ],
      } as unknown as LayoutNode,
      layoutHydrated: true,
    });
    handleUIAction({
      action: "open_document",
      params: { document_id: "doc-1", dataset_id: "chunks-1", block_ids: ["agent-1", "agent-2"] },
    });
    openDocumentInArtifacts("vp-table", {
      documentId: "doc-1",
      page: 7,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
    });
    const layout = useViewportStore.getState().layout as unknown as {
      children: { id: string; state?: Record<string, unknown> }[];
    };

    open(layout.children.find((c) => c.id === "vp-art")!.state!);

    const props = mockDocView.mock.calls.at(-1)![0];
    expect(props.blockIds).toBeUndefined();
    expect(props).toMatchObject({
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
    });
  });

  it("hands the request's identity to the document view", () => {
    open({ requestId: "r1" });

    expect(mockDocView).toHaveBeenLastCalledWith(
      expect.objectContaining({ requestId: "r1" }),
    );
  });

  it("returns to the document after Back to the list when it is opened again", async () => {
    const client = new QueryClient();
    const tree = (state: Record<string, unknown>) => (
      <QueryClientProvider client={client}>
        <ArtifactsViewport id="vp" state={state} />
      </QueryClientProvider>
    );
    useChatUIStore.setState({
      artifacts: [
        {
          id: "doc-1",
          title: "Q3 Report.pdf",
          content: "",
          type: "document",
          mimeType: "application/pdf",
          version: 1,
          persisted: true,
        },
      ],
      activeArtifactId: "doc-1",
    });
    const { rerender } = render(tree({ objectId: "doc-1", requestId: "r1" }));
    expect(screen.getByTestId("document-view")).toBeInTheDocument();

    // Back to the artifact list.
    fireEvent.click(screen.getByTestId("lucide-arrowleft").closest("button")!);
    expect(screen.queryByTestId("document-view")).not.toBeInTheDocument();

    // The same target, requested again: only the requestId differs.
    rerender(tree({ objectId: "doc-1", requestId: "r2" }));

    expect(await screen.findByTestId("document-view")).toBeInTheDocument();
  });

  it("keeps the Sources panel for a persisted document", () => {
    open();

    expect(screen.getByText("Sources")).toBeInTheDocument();
  });
});
