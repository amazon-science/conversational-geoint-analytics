/**
 * CONTRACT — datasetPersistedRenderer (ToolRenderer):
 *
 * match(_toolName, result):
 *   - true iff the result parses as a dataset: an object (or JSON string of
 *     an object) with a truthy `id` AND at least one of `title`/`structure`.
 *   - false for invalid JSON strings, objects missing id, objects with id
 *     but neither title nor structure, null/undefined/numbers.
 *
 * summary(_toolName, result):
 *   - joins available parts with " — ": quoted title, the size reading
 *     ("<n> rows" for a structured dataset, "<n> bytes" otherwise — `size` is
 *     ONE overloaded field; size 0 is still reported), and lowercased structure.
 *   - "Dataset persisted" when the result is not a parseable dataset.
 *
 * detail(_toolName, result):
 *   - null when the result is not a parseable dataset.
 *   - otherwise renders a card with:
 *     - the title (falling back to "Untitled"),
 *     - a lowercased structure badge when structure is present,
 *     - an "Open Dataset" link (DatasetLink) for the dataset id,
 *     - a locale-formatted size line when size != null (incl. 0), read as
 *       rows or bytes according to structure,
 *     - up to 8 column-name chips (from dimensions.tabular.columns), with
 *       "+N more" when there are more than 8 columns; no chips section when
 *       columns are absent/empty.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { datasetPersistedRenderer } from "@/components/chat/event-renderers/tool-renderers/dataset-persisted";

const baseDataset = {
  id: "ds-001",
  title: "Ship Positions",
  structure: "structured",
  size: 1234,
  dimensions: {
    tabular: {
      columns: [
        { name: "mmsi", type: "VARCHAR" },
        { name: "lat", type: "DOUBLE" },
        { name: "lon", type: "DOUBLE" },
      ],
    },
  },
};

describe("datasetPersistedRenderer.match", () => {
  it("matches an object result with id and title", () => {
    expect(datasetPersistedRenderer.match("AnyTool", baseDataset)).toBe(true);
  });

  it("matches an object result with id and structure but no title", () => {
    expect(
      datasetPersistedRenderer.match("AnyTool", { id: "ds-2", structure: "blob" }),
    ).toBe(true);
  });

  it("matches a JSON string result describing a dataset", () => {
    expect(
      datasetPersistedRenderer.match("AnyTool", JSON.stringify(baseDataset)),
    ).toBe(true);
  });

  it("matches JSON strings with id and only one of title/structure", () => {
    expect(
      datasetPersistedRenderer.match(
        "AnyTool",
        JSON.stringify({ id: "ds-t", title: "Title Only" }),
      ),
    ).toBe(true);
    expect(
      datasetPersistedRenderer.match(
        "AnyTool",
        JSON.stringify({ id: "ds-s", structure: "blob" }),
      ),
    ).toBe(true);
  });

  it("rejects invalid JSON strings", () => {
    expect(datasetPersistedRenderer.match("AnyTool", "not json {")).toBe(false);
  });

  it("rejects objects missing id", () => {
    expect(
      datasetPersistedRenderer.match("AnyTool", { title: "No Id", structure: "structured" }),
    ).toBe(false);
  });

  it("rejects objects with id but neither title nor structure", () => {
    expect(datasetPersistedRenderer.match("AnyTool", { id: "ds-3" })).toBe(false);
    expect(
      datasetPersistedRenderer.match("AnyTool", JSON.stringify({ id: "ds-3" })),
    ).toBe(false);
  });

  it("rejects null and non-object primitives", () => {
    expect(datasetPersistedRenderer.match("AnyTool", null)).toBe(false);
    expect(datasetPersistedRenderer.match("AnyTool", undefined)).toBe(false);
    expect(datasetPersistedRenderer.match("AnyTool", 42)).toBe(false);
  });
});

describe("datasetPersistedRenderer.summary", () => {
  it("joins quoted title, locale row count, and lowercased structure", () => {
    expect(datasetPersistedRenderer.summary("AnyTool", baseDataset)).toBe(
      '"Ship Positions" — 1,234 rows — structured',
    );
  });

  it("works from a JSON string result", () => {
    expect(
      datasetPersistedRenderer.summary("AnyTool", JSON.stringify(baseDataset)),
    ).toBe('"Ship Positions" — 1,234 rows — structured');
  });

  it("omits missing parts (no size, no structure)", () => {
    expect(
      datasetPersistedRenderer.summary("AnyTool", { id: "ds-4", title: "Just Title" }),
    ).toBe('"Just Title"');
  });

  it("includes a zero size as '0 rows'", () => {
    expect(
      datasetPersistedRenderer.summary("AnyTool", {
        id: "ds-5",
        title: "Empty",
        structure: "structured",
        size: 0,
      }),
    ).toBe('"Empty" — 0 rows — structured');
  });

  it("reads a blob's size as bytes, not rows", () => {
    // `size` is one overloaded field (WorkspaceRef.size: rows for STRUCTURED,
    // bytes for BLOB/UNSTRUCTURED). Labelling it "rows" unconditionally told the
    // reader a 2 MB PDF had two million records.
    expect(
      datasetPersistedRenderer.summary("AnyTool", {
        id: "ds-b",
        title: "Scan",
        structure: "blob",
        size: 2_097_152,
      }),
    ).toBe('"Scan" — 2,097,152 bytes — blob');
  });

  it("uses only structure when title is absent", () => {
    expect(
      datasetPersistedRenderer.summary("AnyTool", { id: "ds-6", structure: "blob" }),
    ).toBe("blob");
  });

  it("falls back to 'Dataset persisted' for unparseable results", () => {
    expect(datasetPersistedRenderer.summary("AnyTool", null)).toBe(
      "Dataset persisted",
    );
    expect(datasetPersistedRenderer.summary("AnyTool", "not json {")).toBe(
      "Dataset persisted",
    );
    expect(datasetPersistedRenderer.summary("AnyTool", { id: "ds-7" })).toBe(
      "Dataset persisted",
    );
  });
});

describe("datasetPersistedRenderer.detail", () => {
  it("returns null for unparseable results", () => {
    expect(datasetPersistedRenderer.detail("AnyTool", null)).toBeNull();
    expect(datasetPersistedRenderer.detail("AnyTool", "not json {")).toBeNull();
    expect(datasetPersistedRenderer.detail("AnyTool", { id: "only-id" })).toBeNull();
  });

  it("renders title, structure badge, row count, and dataset link", () => {
    render(<>{datasetPersistedRenderer.detail("AnyTool", baseDataset)}</>);

    expect(screen.getByText("Ship Positions")).toBeInTheDocument();
    expect(screen.getByText("structured")).toBeInTheDocument();
    expect(
      screen.getByText((1234).toLocaleString() + " rows"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Open Dataset/ }),
    ).toBeInTheDocument();
  });

  it("falls back to 'Untitled' when title is missing", () => {
    render(
      <>{datasetPersistedRenderer.detail("AnyTool", { id: "ds-8", structure: "blob" })}</>,
    );
    expect(screen.getByText("Untitled")).toBeInTheDocument();
    expect(screen.getByText("blob")).toBeInTheDocument();
  });

  it("omits structure badge and row count when absent", () => {
    render(
      <>{datasetPersistedRenderer.detail("AnyTool", { id: "ds-9", title: "Bare" })}</>,
    );
    expect(screen.getByText("Bare")).toBeInTheDocument();
    expect(screen.queryByText(/rows/)).not.toBeInTheDocument();
  });

  it("renders a '0 rows' line when size is zero", () => {
    render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-10",
          title: "Empty",
          structure: "structured",
          size: 0,
        })}
      </>,
    );
    expect(screen.getByText("0 rows")).toBeInTheDocument();
  });

  it("renders an unstructured object's size as bytes", () => {
    render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-11",
          title: "Report",
          structure: "unstructured",
          size: 4096,
        })}
      </>,
    );
    expect(screen.getByText("4,096 bytes")).toBeInTheDocument();
    expect(screen.queryByText(/rows/)).not.toBeInTheDocument();
  });

  it("renders all column chips when there are 8 or fewer, with no '+N more'", () => {
    render(<>{datasetPersistedRenderer.detail("AnyTool", baseDataset)}</>);
    expect(screen.getByText("mmsi")).toBeInTheDocument();
    expect(screen.getByText("lat")).toBeInTheDocument();
    expect(screen.getByText("lon")).toBeInTheDocument();
    expect(screen.queryByText(/more/)).not.toBeInTheDocument();
  });

  it("renders exactly 8 columns with no '+N more' (boundary)", () => {
    const columns = Array.from({ length: 8 }, (_, i) => ({
      name: `col_${i}`,
      type: "VARCHAR",
    }));
    render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-8cols",
          title: "Exactly Eight",
          dimensions: { tabular: { columns } },
        })}
      </>,
    );
    for (let i = 0; i < 8; i++) {
      expect(screen.getByText(`col_${i}`)).toBeInTheDocument();
    }
    expect(screen.queryByText(/more/)).not.toBeInTheDocument();
  });

  it("caps column chips at 8 and shows '+N more' for the rest", () => {
    const columns = Array.from({ length: 11 }, (_, i) => ({
      name: `col_${i}`,
      type: "VARCHAR",
    }));
    render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-11",
          title: "Wide",
          dimensions: { tabular: { columns } },
        })}
      </>,
    );
    for (let i = 0; i < 8; i++) {
      expect(screen.getByText(`col_${i}`)).toBeInTheDocument();
    }
    expect(screen.queryByText("col_8")).not.toBeInTheDocument();
    expect(screen.queryByText("col_10")).not.toBeInTheDocument();
    expect(screen.getByText("+3 more")).toBeInTheDocument();
  });

  it("renders no column chips when tabular is explicitly null", () => {
    // The tabular field is typed loose (LooseTabularInfo) because tool
    // results are unvalidated JSON — an explicit null must not throw.
    const { container } = render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-null-tabular",
          title: "Null Tabular",
          dimensions: { tabular: null },
        })}
      </>,
    );
    expect(screen.getByText("Null Tabular")).toBeInTheDocument();
    expect(container.querySelector(".flex.flex-wrap")).toBeNull();
  });

  it("renders no column chips when columns is an empty array", () => {
    const { container } = render(
      <>
        {datasetPersistedRenderer.detail("AnyTool", {
          id: "ds-12",
          title: "No Cols",
          dimensions: { tabular: { columns: [] } },
        })}
      </>,
    );
    expect(container.querySelector(".flex.flex-wrap")).toBeNull();
  });
});
