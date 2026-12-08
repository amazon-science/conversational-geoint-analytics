/**
 * Contract for DocumentArtifactView
 * (components/viewports/document/document-artifact-view.tsx):
 *
 * - With no focused citation the document opens plain: no highlights, on
 *   `page` or page 1.
 * - With a focused citation it opens on that citation's page and draws every
 *   citation of the SAME answer (response_id) that is on this document and has
 *   a bbox and page, labelled by reference number. Citations of other
 *   answers, other documents, or without a bbox are not drawn.
 * - The focused citation is the active one.
 * - An explicit `page` wins over the focused citation's page.
 * - Selection sync is opt-in (syncSelection). Without it the explorer's selection
 *   is neither read nor written: a derived table's rows are a different dataset
 *   from the boxes' source, so a selection key for the extraction would never
 *   match a row, and writing one would replace the reader's selection with a row
 *   that is not on screen. Clicking a box still emphasises it locally.
 * - blockIds (the table's block_id values, as an agent names them) are looked
 *   up in the table; unknown ones are ignored.
 * - Extracted-text rows (blocksDatasetId): every row of this document with a
 *   page and bbox is drawn, or only blockRowIds when given (opening on the
 *   first). A row newly selected in the explorer takes the reader to its box;
 *   clearing the selection leaves the page; clicking a box selects its row;
 *   other datasets' selections are ignored.
 * - A new requestId counts as a new request even when every other value is
 *   identical (re-opening the same row after paging away puts the reader back
 *   on it); an unchanged one leaves the reader's own paging alone.
 * - When a different citation is pushed in, the viewer follows it (page and
 *   active box); between pushes the reader's own paging is left alone.
 */
import React from "react";
import { render, screen, act } from "@testing-library/react";
import "@testing-library/jest-dom";

type ViewerProps = {
  page: number;
  onPageChange: (p: number) => void;
  onSelectHighlight?: (id: string) => void;
  highlights: { id: string; page: number; label?: number | string }[];
  activeHighlightId?: string | null;
};
const mockViewer = jest.fn();
jest.mock("@/components/viewports/document/document-viewer", () => ({
  DocumentViewer: (props: ViewerProps) => {
    mockViewer(props);
    return (
      <div data-testid="viewer" data-page={props.page} data-active={props.activeHighlightId ?? ""}>
        {props.highlights.map((h) => (
          <span key={h.id} data-testid={`hl-${h.id}`}>{h.label}</span>
        ))}
        <button onClick={() => props.onPageChange(7)}>go-7</button>
        <button onClick={() => props.onSelectHighlight?.("row-0")}>pick-row-0</button>
      </div>
    );
  },
}));

import { DocumentArtifactView } from "@/components/viewports/document/document-artifact-view";
import { useCitationStore, type Citation } from "@/lib/store/citation-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";

let mockBlockRows: Record<string, unknown>[] = [];
jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: (id: string | null) => ({
    data: id ? { data: mockBlockRows } : undefined,
  }),
}));

const bbox = { left: 0.1, top: 0.1, width: 0.3, height: 0.05 };

function cite(overrides: Partial<Citation>): Citation {
  return {
    citation_id: "c1",
    document_id: "doc-1",
    response_id: "r1",
    text: "t",
    page: 3,
    reference_number: 1,
    bbox,
    ...overrides,
  };
}

function seed(...citations: Citation[]) {
  act(() => {
    useCitationStore.getState().reset();
    citations.forEach((c) => useCitationStore.getState().addCitation(c));
  });
}

const view = (props: Partial<React.ComponentProps<typeof DocumentArtifactView>> = {}) => (
  <DocumentArtifactView
    documentId="doc-1"
    mimeType="application/pdf"
    title="Report"
    {...props}
  />
);

beforeEach(() => {
  mockViewer.mockClear();
  mockBlockRows = [];
  useSelectionStore.setState({ selectedFeatureIds: [] });
});

describe("DocumentArtifactView", () => {
  it("opens plain on page 1 with nothing focused", () => {
    seed(cite({}));
    render(view());

    expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "1");
    expect(screen.queryByTestId("hl-c1")).not.toBeInTheDocument();
  });

  it("opens on the focused citation's page and draws its whole answer", () => {
    seed(
      cite({ citation_id: "c1", reference_number: 2, page: 3 }),
      cite({ citation_id: "c2", reference_number: 1, page: 5 }),
      cite({ citation_id: "other-answer", response_id: "r2" }),
      cite({ citation_id: "other-doc", document_id: "doc-2" }),
      cite({ citation_id: "no-box", bbox: undefined }),
    );
    render(view({ citationId: "c1" }));

    const viewer = screen.getByTestId("viewer");
    expect(viewer).toHaveAttribute("data-page", "3");
    expect(viewer).toHaveAttribute("data-active", "c1");
    // Ordered by reference number; only same-answer, same-document, with a box.
    const drawn = mockViewer.mock.calls.at(-1)![0].highlights;
    expect(drawn.map((h: { id: string }) => h.id)).toEqual(["c2", "c1"]);
    expect(screen.getByTestId("hl-c2")).toHaveTextContent("1");
  });

  it("lets an explicit page win over the citation's page", () => {
    seed(cite({ page: 3 }));
    render(view({ citationId: "c1", page: 9 }));

    expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "9");
  });

  it("follows a newly pushed citation but keeps the reader's own paging between pushes", () => {
    seed(
      cite({ citation_id: "c1", page: 3 }),
      cite({ citation_id: "c2", response_id: "r2", page: 8, reference_number: 1 }),
    );
    const { rerender } = render(view({ citationId: "c1" }));

    act(() => screen.getByText("go-7").click());
    expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "7");

    rerender(view({ citationId: "c1" }));
    expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "7");

    rerender(view({ citationId: "c2" }));
    expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "8");
    expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "c2");
  });

  describe("requestId", () => {
    it("brings the reader back to the requested page when the SAME target is opened again", () => {
      seed(cite({ citation_id: "c1", page: 3 }));
      const { rerender } = render(view({ citationId: "c1", requestId: "r1" }));
      act(() => screen.getByText("go-7").click());
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "7");

      // Every other value is identical; only the request is new.
      rerender(view({ citationId: "c1", requestId: "r2" }));

      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "3");
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "c1");
    });

    it("leaves the reader's paging alone while the request is unchanged", () => {
      seed(cite({ citation_id: "c1", page: 3 }));
      const { rerender } = render(view({ citationId: "c1", requestId: "r1" }));
      act(() => screen.getByText("go-7").click());

      rerender(view({ citationId: "c1", requestId: "r1" }));

      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "7");
    });

    it("re-opens an explicit page the reader had left", () => {
      const { rerender } = render(view({ page: 4, requestId: "r1" }));
      act(() => screen.getByText("go-7").click());
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "7");

      rerender(view({ page: 4, requestId: "r2" }));

      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "4");
    });
  });

  describe("extracted-text rows", () => {
    const box = { bbox_left: 0.1, bbox_top: 0.1, bbox_width: 0.2, bbox_height: 0.05 };
    beforeEach(() => {
      mockBlockRows = [
        { document_id: "doc-1", page: 2, block_type: "LAYOUT_TEXT", ...box },
        { document_id: "doc-1", page: 6, block_type: "TABLE", ...box },
        { document_id: "doc-2", page: 1, block_type: "LAYOUT_TEXT", ...box },
      ];
    });
    const drawn = () =>
      (mockViewer.mock.calls.at(-1)![0].highlights as { id: string }[]).map((h) => h.id);

    it("draws every row of this document when no rows are named", () => {
      render(view({ blocksDatasetId: "ds-1" }));

      expect(drawn()).toEqual(["row-0", "row-1"]);
    });

    it("draws only the named rows and opens on the first one", () => {
      render(view({ blocksDatasetId: "ds-1", blockRowIds: ["row-1"] }));

      expect(drawn()).toEqual(["row-1"]);
      const viewer = screen.getByTestId("viewer");
      expect(viewer).toHaveAttribute("data-page", "6");
      expect(viewer).toHaveAttribute("data-active", "row-1");
    });

    it("draws the blocks named by block_id, looked up in the table", () => {
      mockBlockRows = [
        { block_id: "b-a", document_id: "doc-1", page: 2, ...box },
        { block_id: "b-b", document_id: "doc-1", page: 6, ...box },
        { block_id: "b-c", document_id: "doc-1", page: 6, ...box },
      ];
      render(view({ blocksDatasetId: "ds-1", blockIds: ["b-b", "nope"] }));

      expect(drawn()).toEqual(["row-1"]);
      const viewer = screen.getByTestId("viewer");
      expect(viewer).toHaveAttribute("data-page", "6");
      expect(viewer).toHaveAttribute("data-active", "row-1");
    });

    it("lets an explicit page win over the row's page", () => {
      render(view({ blocksDatasetId: "ds-1", blockRowIds: ["row-1"], page: 9 }));

      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "9");
    });

    it("jumps to a row newly selected in the explorer, and stays put when it is cleared", () => {
      render(view({ blocksDatasetId: "ds-1", syncSelection: true }));
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "1");

      act(() => useSelectionStore.setState({ selectedFeatureIds: ["ds-1::row-1"] }));
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "6");
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "row-1");

      act(() => useSelectionStore.setState({ selectedFeatureIds: [] }));
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "6");
    });

    it("selects the row in the explorer when its box is clicked", () => {
      render(view({ blocksDatasetId: "ds-1", syncSelection: true }));

      act(() => screen.getByText("pick-row-0").click());

      expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["ds-1::row-0"]);
      expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "row-0");
    });

    describe("without syncSelection (a table derived from the extraction)", () => {
      // The explorer is showing a different dataset than the boxes' source, so
      // its rows never share ids with the boxes.
      it("does not move the box when the explorer selects a row, even one with the extraction's key", () => {
        render(view({ blocksDatasetId: "ds-1" }));

        act(() => useSelectionStore.setState({ selectedFeatureIds: ["ds-1::row-1"] }));

        expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "1");
        expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "");
      });

      it("leaves the reader's selection alone when a box is clicked, but still emphasises it", () => {
        render(view({ blocksDatasetId: "ds-1" }));
        act(() => useSelectionStore.setState({ selectedFeatureIds: ["derived-table::row-9"] }));

        act(() => screen.getByText("pick-row-0").click());

        expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
          "derived-table::row-9",
        ]);
        expect(screen.getByTestId("viewer")).toHaveAttribute("data-active", "row-0");
      });
    });

    it("ignores selections from other datasets", () => {
      render(view({ blocksDatasetId: "ds-1", syncSelection: true }));

      act(() => useSelectionStore.setState({ selectedFeatureIds: ["other::row-1"] }));

      expect(screen.getByTestId("viewer")).toHaveAttribute("data-page", "1");
    });
  });
});
