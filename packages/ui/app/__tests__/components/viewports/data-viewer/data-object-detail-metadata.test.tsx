/**
 * DataObjectDetail Metadata tab contract
 * (components/viewports/data-viewer/data-object-detail.tsx)
 *
 * Xylem's WorkspaceObject.size is overloaded: it carries a RECORD COUNT for
 * structured objects and a BYTE COUNT only for unstructured/blob content
 * (heartwood: "Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED)").
 * The Properties list must therefore:
 *
 *  - never byte-format `size` for a structured object (a 6-row Iceberg table
 *    must not read "6 B");
 *  - use `size` as the row count when current_count is not populated, with
 *    current_count winning when both are present;
 *  - byte-format `size` only for unstructured/blob objects.
 *
 * Boundaries mocked: the react-query data hooks and the SDK client.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import type { WorkspaceObject } from "@fangorn/core";

// --- Boundary mocks ----------------------------------------------------------

const mockUseWorkspaceObject = jest.fn();

jest.mock("@/hooks/use-workspace-objects", () => ({
  useWorkspaceObject: (...args: unknown[]) => mockUseWorkspaceObject(...args),
  useObjectData: () => ({ data: undefined, isLoading: false, error: null }),
  useObjectSchema: () => ({ data: undefined }),
  useDeleteDataset: () => ({ mutate: jest.fn(), isPending: false }),
}));

jest.mock("@/hooks/use-dataset-lineage", () => ({
  useDatasetLineage: () => ({ data: undefined, isLoading: false }),
}));

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({}),
}));

import { DataObjectDetail } from "@/components/viewports/data-viewer/data-object-detail";

// --- Fixtures ----------------------------------------------------------------

function makeObj(overrides: Partial<WorkspaceObject>): WorkspaceObject {
  return {
    id: "obj-1",
    workspace_id: "ws-1",
    title: "Vessel positions",
    source: "ais/dk",
    status: "complete",
    structure: "structured",
    table_format: "iceberg",
    current_count: 0,
    size: null,
    columns: null,
    dimensions: null,
    annotations: null,
    fill_pattern: null,
    mime_type: null,
    ...overrides,
  } as unknown as WorkspaceObject;
}

function renderMetadata(obj: WorkspaceObject) {
  mockUseWorkspaceObject.mockReturnValue({ data: obj, isLoading: false });
  return render(
    <DataObjectDetail
      viewportId="vp-1"
      objectId={obj.id}
      onBack={() => {}}
      activeTab="metadata"
      onTabChange={() => {}}
    />,
  );
}

/** The value cell of a Properties row, or null when the row is absent. */
function propertyValue(label: string): string | null {
  const cell = screen.queryByText(label, { selector: "span" });
  return cell?.nextElementSibling?.textContent ?? null;
}

describe("Metadata tab size reporting", () => {
  it("reports a structured object's size as rows, never as bytes", () => {
    renderMetadata(
      makeObj({
        size: 6,
        current_count: 0,
        columns: Array.from({ length: 12 }, (_, i) => ({
          name: `c${i}`,
          type: "VARCHAR",
        })),
      }),
    );

    expect(propertyValue("Rows")).toBe("6");
    expect(propertyValue("Size")).toBeNull();
    expect(screen.queryByText("6 B")).toBeNull();
    // The Shape line reports the same count.
    expect(screen.getByText("· 6 rows")).toBeInTheDocument();
  });

  it("prefers current_count over size when both are populated", () => {
    renderMetadata(makeObj({ size: 6, current_count: 1234 }));

    expect(propertyValue("Rows")).toBe("1,234");
    expect(propertyValue("Size")).toBeNull();
  });

  it("byte-formats size for unstructured content", () => {
    renderMetadata(
      makeObj({
        structure: "unstructured",
        table_format: null,
        mime_type: "text/markdown",
        size: 2048,
      }),
    );

    expect(propertyValue("Size")).toBe("2.0 KB");
    expect(propertyValue("Rows")).toBeNull();
  });

  it("omits both rows and size when the object reports neither", () => {
    renderMetadata(makeObj({ size: 0, current_count: 0 }));

    expect(propertyValue("Rows")).toBeNull();
    expect(propertyValue("Size")).toBeNull();
  });
});
