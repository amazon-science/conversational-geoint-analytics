/**
 * DataObjectDetail Rows tab — "Open Artifact" for extracted text
 * (components/viewports/data-viewer/data-object-detail.tsx, hooks/use-block-source.ts)
 *
 * A row of an extracted-text table (AnalyzeDocument output, or a query over it)
 * gets an "Open Artifact" action that shows the source document on the row's
 * page with that row's bounding box outlined.
 *
 * Eligibility comes from PROVENANCE, following the same signal Xylem uses to
 * validate a citation (applied more strictly, since a viewer must pick exactly
 * one document): the table's lineage must contain a dataset the
 * text-extraction tool wrote (its recorded `transformation`), and the document
 * is the BLOB that extraction's producing invocation read, found by following
 * edges. Page and bbox columns alone never qualify, and neither does a table
 * whose lineage merely contains a blob. The document must also be a
 * PDF/PNG/JPEG the viewer can render.
 *
 * Ambiguity is refused rather than guessed: an extraction with no blob input or
 * several, or a lineage holding several extractions (a join of two documents),
 * offers no action unless the table's own document_id values name exactly one.
 *
 * Selection sync is requested only when the table on screen is the one holding
 * the geometry (syncSelection true). A derived table's rows are a different
 * dataset from the extraction its boxes come from, so it opens with
 * syncSelection false.
 *
 * Per row: only rows with a complete bbox and a page get the action (a PAGE
 * block has none). Clicking it opens the document (row.page, that row only)
 * through openDocumentInArtifacts and does NOT select the row.
 *
 * A table derived from extracted text that kept block_id but dropped the
 * geometry also qualifies: each row is looked up by block_id in the EXTRACTION
 * found in its lineage, and the box drawn is that source row's. Rows whose
 * block_id is not found or has no drawable box, and aggregates with no block_id,
 * get nothing.
 *
 * Boundaries mocked: the react-query data hooks, lineage, and the opener.
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

const GEOMETRY_COLUMNS = ["page", "bbox_left", "bbox_top", "bbox_width", "bbox_height"];
const col = (name: string) => ({ name, type: "DOUBLE", nullable: true });

const TABLE = {
  id: "ds-1",
  title: "Q3 text",
  source: "text-analysis",
  structure: "structured",
  table_format: "parquet",
  mime_type: null,
  dimensions: null,
  annotations: null,
};
const PDF = { id: "doc-1", title: "Q3.pdf", structure: "blob", mime_type: "application/pdf" };
const PDF_2 = { id: "doc-2", title: "Q4.pdf", structure: "blob", mime_type: "application/pdf" };
const TIFF = { id: "doc-tiff", title: "scan.tiff", structure: "blob", mime_type: "image/tiff" };

let mockSchemaColumns: ReturnType<typeof col>[] = [];
let mockRows: Record<string, unknown>[] = [];
// Rows of other datasets (the extraction a derived table looks blocks up in).
let mockRowsById: Record<string, Record<string, unknown>[]> = {};
let mockLineage: unknown;
const mockLineageRequests: unknown[] = [];
const OBJECTS: Record<string, unknown> = {
  "ds-1": TABLE,
  "doc-1": PDF,
  "doc-2": PDF_2,
  "doc-tiff": TIFF,
};

jest.mock("@/hooks/use-workspace-objects", () => ({
  useWorkspaceObject: (id: string | null) => ({
    data: id ? OBJECTS[id] : undefined,
    isLoading: false,
  }),
  useObjectData: (id: string | null) => ({
    data: id ? { data: mockRowsById[id] ?? mockRows } : undefined,
    isLoading: false,
    error: null,
  }),
  useObjectSchema: (id: string | null) => ({
    data: id ? { columns: mockSchemaColumns } : undefined,
    isLoading: false,
  }),
  useDeleteDataset: () => ({ mutate: jest.fn(), isPending: false }),
}));

jest.mock("@/hooks/use-dataset-lineage", () => ({
  useDatasetLineage: (id: string | null, options: unknown) => {
    if (id) mockLineageRequests.push({ id, options });
    return { data: id ? mockLineage : undefined, isLoading: false };
  },
}));

jest.mock("@fangorn/react", () => ({ useFangorn: () => ({}) }));

const mockOpen = jest.fn();
jest.mock("@/lib/viewports/open-document", () => ({
  openDocumentInArtifacts: (...args: unknown[]) => mockOpen(...args),
}));

import { DataObjectDetail } from "@/components/viewports/data-viewer/data-object-detail";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { CITATION_LINEAGE_DEPTH, EXTRACTION_LINEAGE_DEPTH } from "@/lib/documents/chunk-columns";

const TEXT_EXTRACTION = "textract_analysis";

type N = Record<string, unknown>;
const dataset = (id: string, extra: N = {}): N => ({
  id,
  type: "dataset",
  label: id,
  structure: "structured",
  ...extra,
});
const blob = (id: string): N => dataset(id, { structure: "blob" });
const extraction = (id: string): N => dataset(id, { transformation: TEXT_EXTRACTION });
const invocation = (id: string): N => ({ id, type: "invocation", label: "AnalyzeDocument" });

/** Graph of `root` extracted from `document`: document -> inv -> root. */
function extractedFrom(root: string, document: string, inv = `inv-${root}`) {
  return {
    nodes: [extraction(root), invocation(inv), blob(document)],
    edges: [
      { source: document, target: inv },
      { source: inv, target: root },
    ],
  };
}
const graph = (rootId: string, ...parts: { nodes: N[]; edges: N[] }[]) => ({
  root_id: rootId,
  nodes: parts.flatMap((p) => p.nodes),
  edges: parts.flatMap((p) => p.edges),
});

const block = (text: string, extra: Record<string, unknown> = {}) => ({
  block_id: `b-${text}`,
  block_type: "LAYOUT_TEXT",
  document_id: "doc-1",
  page: 3,
  text,
  bbox_left: 0.1,
  bbox_top: 0.2,
  bbox_width: 0.5,
  bbox_height: 0.05,
  ...extra,
});

const EXTRACTED_COLUMNS = [col("block_id"), col("block_type"), col("document_id"), col("text"), ...GEOMETRY_COLUMNS.map(col)];

function renderRows() {
  return render(
    <DataObjectDetail
      viewportId="vp-1"
      objectId="ds-1"
      onBack={() => {}}
      activeTab="rows"
      onTabChange={() => {}}
    />,
  );
}

beforeEach(() => {
  mockOpen.mockClear();
  mockLineageRequests.length = 0;
  mockRowsById = {};
  mockSchemaColumns = EXTRACTED_COLUMNS;
  mockLineage = graph("ds-1", extractedFrom("ds-1", "doc-1"));
  mockRows = [block("Revenue grew"), block("Page header", { block_type: "PAGE", bbox_width: null }), block("Totals", { page: 7 })];
  useSelectionStore.setState({ selectedFeatureIds: [], hoveredFeatureId: null });
});

describe("Open Artifact on extracted-text rows", () => {
  it("offers the action only on rows that have a bounding box", () => {
    renderRows();

    expect(screen.getAllByText("Open Artifact")).toHaveLength(2);
    const header = screen.getByText("Page header").closest("tr")!;
    expect(header).not.toHaveTextContent("Open Artifact");
  });

  it("opens that row's page and box, and does not select the row", () => {
    renderRows();

    const totals = screen.getByText("Totals").closest("tr")!;
    fireEvent.click(totals.querySelector("button")!);

    expect(mockOpen).toHaveBeenCalledWith("vp-1", {
      documentId: "doc-1",
      page: 7,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-2"],
      syncSelection: true,
    });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]);
  });

  it("takes the document from the extraction's input, not from a document_id column", () => {
    mockSchemaColumns = EXTRACTED_COLUMNS.filter((c) => c.name !== "document_id");
    mockRows = [block("Revenue grew"), block("Costs fell")].map(({ document_id: _d, ...r }) => r);
    renderRows();

    fireEvent.click(screen.getAllByText("Open Artifact")[0]);

    expect(mockOpen).toHaveBeenCalledWith(
      "vp-1",
      expect.objectContaining({ documentId: "doc-1", blocksDatasetId: "ds-1" }),
    );
  });

  it("still finds the document when document_id is present but NULL on every row", () => {
    // A join, or `SELECT NULL AS document_id`, keeps the column and loses the
    // values. Provenance does not read them, so the document comes from the
    // extraction in the lineage.
    mockRows = [
      block("Revenue grew", { document_id: null }),
      block("Costs fell", { document_id: null }),
    ];
    renderRows();

    fireEvent.click(screen.getAllByText("Open Artifact")[0]);

    expect(mockOpen).toHaveBeenCalledWith("vp-1", {
      documentId: "doc-1",
      page: 3,
      blocksDatasetId: "ds-1",
      blockRowIds: ["row-0"],
      syncSelection: true,
    });
  });

  it("asks for the ancestors, one derivation step past Xylem's citation limit", () => {
    renderRows();

    // Not the whole graph, and not just the citation limit (4): the extraction
    // can sit 4 steps away and its document is the blob one step beyond it.
    expect(mockLineageRequests).toContainEqual({
      id: "ds-1",
      options: { direction: "ancestors", depth: 5 },
    });
    expect(EXTRACTION_LINEAGE_DEPTH).toBe(CITATION_LINEAGE_DEPTH + 1);
  });
});

describe("What does not qualify", () => {
  it("is not offered on a dataframe without page and bbox columns, and fetches no lineage", () => {
    mockSchemaColumns = [col("name"), col("value")];
    mockRows = [{ name: "a", value: 1 }];
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
    expect(mockLineageRequests).toEqual([]);
  });

  it("is not offered when page and bbox columns exist but nothing in the lineage is an extraction", () => {
    // The columns look right and the lineage even contains a PDF, but no
    // dataset in it was written by the text-extraction tool.
    mockLineage = graph("ds-1", {
      nodes: [dataset("ds-1"), invocation("inv-1"), blob("doc-1")],
      edges: [
        { source: "doc-1", target: "inv-1" },
        { source: "inv-1", target: "ds-1" },
      ],
    });
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is not offered when the extraction's document is one the viewer cannot render (TIFF)", () => {
    mockLineage = graph("ds-1", extractedFrom("ds-1", "doc-tiff"));
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is not offered when the extraction read no blob", () => {
    mockLineage = graph("ds-1", {
      nodes: [extraction("ds-1"), invocation("inv-1"), dataset("not-a-blob")],
      edges: [
        { source: "not-a-blob", target: "inv-1" },
        { source: "inv-1", target: "ds-1" },
      ],
    });
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is not offered when the extraction read several blobs (it cannot name one document)", () => {
    mockLineage = graph("ds-1", {
      nodes: [extraction("ds-1"), invocation("inv-1"), blob("doc-1"), blob("doc-2")],
      edges: [
        { source: "doc-1", target: "inv-1" },
        { source: "doc-2", target: "inv-1" },
        { source: "inv-1", target: "ds-1" },
      ],
    });
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is not offered when the graph has no edges to follow", () => {
    mockLineage = graph("ds-1", { nodes: [extraction("ds-1"), blob("doc-1")], edges: [] });
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });
});

describe("A lineage with more than one blob or extraction", () => {
  it("follows the edges to the extraction's own input, not the first blob in the graph", () => {
    // A join: the table also read another uploaded PDF that appears FIRST in the
    // graph. Only the extraction's producing invocation names its document.
    mockLineage = graph(
      "ds-1",
      { nodes: [blob("doc-2")], edges: [] },
      extractedFrom("ds-1", "doc-1"),
    );
    renderRows();

    fireEvent.click(screen.getAllByText("Open Artifact")[0]);

    expect(mockOpen).toHaveBeenCalledWith(
      "vp-1",
      expect.objectContaining({ documentId: "doc-1" }),
    );
  });

  it("is ambiguous across two extractions, and is not guessed", () => {
    mockSchemaColumns = EXTRACTED_COLUMNS.filter((c) => c.name !== "document_id");
    mockRows = [block("a"), block("b")].map(({ document_id: _d, ...r }) => r);
    mockLineage = graph(
      "ds-1",
      extractedFrom("ex-1", "doc-1"),
      extractedFrom("ex-2", "doc-2"),
    );
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is settled by the table's own document_id when it names exactly one of them", () => {
    mockRows = [block("a", { document_id: "doc-2" }), block("b", { document_id: "doc-2" })];
    mockLineage = graph(
      "ds-1",
      extractedFrom("ex-1", "doc-1"),
      extractedFrom("ex-2", "doc-2"),
    );
    renderRows();

    fireEvent.click(screen.getAllByText("Open Artifact")[0]);

    expect(mockOpen).toHaveBeenCalledWith(
      "vp-1",
      expect.objectContaining({ documentId: "doc-2" }),
    );
  });

  it("stays ambiguous across two extractions when document_id is NULL on every row", () => {
    // Nothing in the rows can settle it, so no document is guessed.
    mockRows = [
      block("a", { document_id: null }),
      block("b", { document_id: null }),
    ];
    mockLineage = graph(
      "ds-1",
      extractedFrom("ex-1", "doc-1"),
      extractedFrom("ex-2", "doc-2"),
    );
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("stays ambiguous when the table's document_id values name several documents", () => {
    mockRows = [block("a", { document_id: "doc-1" }), block("b", { document_id: "doc-2" })];
    mockLineage = graph(
      "ds-1",
      extractedFrom("ex-1", "doc-1"),
      extractedFrom("ex-2", "doc-2"),
    );
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });
});

describe("Open Artifact on tables derived from extracted text (block_id lookup)", () => {
  beforeEach(() => {
    // The table on screen kept block_id but dropped the geometry. Its lineage
    // holds the extraction ("chunks"), which is where blocks are looked up.
    mockSchemaColumns = [col("block_id"), col("n")];
    mockLineage = graph("ds-1", {
      nodes: [dataset("ds-1"), invocation("inv-q"), ...extractedFrom("chunks", "doc-1").nodes],
      edges: [
        { source: "chunks", target: "inv-q" },
        { source: "inv-q", target: "ds-1" },
        ...extractedFrom("chunks", "doc-1").edges,
      ],
    });
    mockRowsById = { chunks: [block("Revenue grew"), block("Page header", { bbox_width: null }), block("Totals", { page: 7 })] };
    mockRows = [
      { block_id: "b-Revenue grew", n: 1 },
      { block_id: "b-unknown", n: 2 },
      { block_id: "b-Totals", n: 3 },
    ];
  });

  it("offers the action on rows whose block_id is found in the extraction", () => {
    renderRows();

    expect(screen.getAllByText("Open Artifact")).toHaveLength(2);
    expect(screen.getByText("b-unknown").closest("tr")).not.toHaveTextContent("Open Artifact");
  });

  it("draws the matching block of the EXTRACTION on its page", () => {
    renderRows();

    const row = screen.getByText("b-Totals").closest("tr")!;
    fireEvent.click(row.querySelector("button")!);

    expect(mockOpen).toHaveBeenCalledWith("vp-1", {
      documentId: "doc-1",
      page: 7,
      blocksDatasetId: "chunks",
      blockRowIds: ["row-2"],
      // The rows on screen are the derived table's, not the extraction's, so
      // selection is not kept in step.
      syncSelection: false,
    });
  });

  it("skips a block that has no drawable box", () => {
    mockRows = [
      { block_id: "b-Page header", n: 1 },
      { block_id: "b-Totals", n: 2 },
    ];
    renderRows();

    expect(screen.getByText("b-Page header").closest("tr")).not.toHaveTextContent("Open Artifact");
    expect(screen.getAllByText("Open Artifact")).toHaveLength(1);
  });

  it("is not offered when no ancestor is a document extraction", () => {
    mockLineage = graph("ds-1", {
      nodes: [dataset("ds-1"), invocation("inv-q"), dataset("chunks"), invocation("inv-x"), blob("doc-1")],
      edges: [
        { source: "chunks", target: "inv-q" },
        { source: "inv-q", target: "ds-1" },
        { source: "doc-1", target: "inv-x" },
        { source: "inv-x", target: "chunks" },
      ],
    });
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });

  it("is not offered for an aggregate that has no block_id", () => {
    mockSchemaColumns = [col("block_type"), col("n")];
    mockRows = [{ block_type: "TABLE", n: 3 }, { block_type: "LAYOUT_TEXT", n: 9 }];
    renderRows();

    expect(screen.queryByText("Open Artifact")).not.toBeInTheDocument();
  });
});
