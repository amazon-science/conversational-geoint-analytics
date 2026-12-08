/**
 * Contract for lib/documents/block-highlights.ts:
 *
 * - hasBlockGeometry: true only when ALL of page, bbox_left, bbox_top,
 *   bbox_width, bbox_height are columns.
 * - rowId matches the explorer Rows tab: the `id` column, else `row-<index>`.
 * - rowsToHighlights turns rows into page-relative boxes (id, page, bbox,
 *   block_type -> kind, text), skipping rows without a page or complete bbox,
 *   accepting numeric strings, and rejecting non-finite values.
 * - With a documentId, rows of another document are skipped; rows with no
 *   document_id are kept.
 * - indexBlocks maps block_id -> { id, page } for drawable rows only (ids as in
 *   the Rows tab), first row winning on a repeat.
 * - documentIds lists the distinct document_id values in first-seen order,
 *   including those of skipped rows.
 */
import {
  hasBlockGeometry,
  indexBlocks,
  rowId,
  rowsToHighlights,
} from "@/lib/documents/block-highlights";

const cols = (...names: string[]) => names.map((name) => ({ name }));
const BOX = { page: 2, bbox_left: 0.1, bbox_top: 0.2, bbox_width: 0.3, bbox_height: 0.04 };

describe("hasBlockGeometry", () => {
  it("requires every geometry column", () => {
    expect(hasBlockGeometry(cols("page", "bbox_left", "bbox_top", "bbox_width", "bbox_height", "text"))).toBe(true);
    expect(hasBlockGeometry(cols("page", "bbox_left", "bbox_top", "bbox_width"))).toBe(false);
    expect(hasBlockGeometry(cols("bbox_left", "bbox_top", "bbox_width", "bbox_height"))).toBe(false);
    expect(hasBlockGeometry([])).toBe(false);
  });
});

describe("rowId", () => {
  it("uses the id column, else the row position", () => {
    expect(rowId({ id: "abc" }, 4)).toBe("abc");
    expect(rowId({ text: "x" }, 4)).toBe("row-4");
  });
});

describe("rowsToHighlights", () => {
  it("maps a row to a box with its kind and text", () => {
    const { highlights } = rowsToHighlights([
      { block_type: "TABLE", text: "a | b", ...BOX },
    ]);

    expect(highlights).toEqual([
      {
        id: "row-0",
        page: 2,
        bbox: { left: 0.1, top: 0.2, width: 0.3, height: 0.04 },
        kind: "TABLE",
        text: "a | b",
      },
    ]);
  });

  it("skips rows missing a page or part of the bbox", () => {
    const { highlights } = rowsToHighlights([
      { ...BOX, page: null },
      { ...BOX, bbox_width: null },
      { ...BOX, bbox_height: undefined },
      { ...BOX, bbox_left: Number.NaN },
      { ...BOX, text: "kept" },
    ]);

    expect(highlights.map((h) => h.id)).toEqual(["row-4"]);
  });

  it("accepts numeric strings but not blanks", () => {
    const { highlights } = rowsToHighlights([
      { page: "3", bbox_left: "0.5", bbox_top: "0.5", bbox_width: "0.1", bbox_height: "0.1" },
      { page: " ", bbox_left: "0.5", bbox_top: "0.5", bbox_width: "0.1", bbox_height: "0.1" },
    ]);

    expect(highlights).toHaveLength(1);
    expect(highlights[0].page).toBe(3);
  });

  it("keeps ids stable with the Rows tab, including rows that are skipped", () => {
    const { highlights } = rowsToHighlights([
      { text: "no box" },
      { id: "custom", ...BOX },
      { ...BOX },
    ]);

    expect(highlights.map((h) => h.id)).toEqual(["custom", "row-2"]);
  });

  it("filters to one document but keeps rows with no document_id", () => {
    const { highlights, documentIds } = rowsToHighlights(
      [
        { document_id: "doc-1", ...BOX },
        { document_id: "doc-2", ...BOX },
        { ...BOX },
      ],
      "doc-1",
    );

    expect(highlights.map((h) => h.id)).toEqual(["row-0", "row-2"]);
    expect(documentIds).toEqual(["doc-1", "doc-2"]);
  });
});

describe("indexBlocks", () => {
  it("indexes drawable blocks by block_id with Rows-tab ids", () => {
    const index = indexBlocks([
      { block_id: "a", ...BOX },
      { block_id: "no-box", page: 1 },
      { text: "no block id", ...BOX },
      { id: "custom", block_id: "b", ...BOX, page: 5 },
      { block_id: "a", ...BOX, page: 9 },
    ]);

    expect([...index.entries()]).toEqual([
      ["a", { id: "row-0", page: 2 }],
      ["b", { id: "custom", page: 5 }],
    ]);
  });
});
