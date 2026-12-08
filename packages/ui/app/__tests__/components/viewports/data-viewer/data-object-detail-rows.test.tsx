/**
 * DataObjectDetail Rows tab selection contract
 * (components/viewports/data-viewer/data-object-detail.tsx)
 *
 * The map highlights features whose namespaced key
 * (`${datasetId}::${featureId}`) is in the selection store, so the Rows tab
 * must read and write that same key shape:
 *
 *  - Clicking a row selects `${objectId}::${featureId}`; Ctrl/Cmd-click
 *    toggles that key in the current selection.
 *  - Hovering a row sets the namespaced hover key; leaving clears it.
 *  - A selection written by the map (namespaced) highlights the row.
 *  - Feature ids resolve as resolveFeatureId does: an empty top-level id
 *    falls back to properties.id.
 *
 * Boundaries mocked: the react-query data hooks and the SDK client.
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// --- Boundary mocks ----------------------------------------------------------

const FC = {
  type: "FeatureCollection",
  features: [
    {
      type: "Feature",
      id: "f1",
      properties: { name: "Alpha" },
      geometry: { type: "Point", coordinates: [0, 0] },
    },
    {
      type: "Feature",
      id: "",
      properties: { id: "p2", name: "Bravo" },
      geometry: { type: "Point", coordinates: [1, 1] },
    },
  ],
};

const OBJ = {
  id: "ds-1",
  workspace_id: "ws-1",
  title: "Vessel positions",
  source: "ais/dk",
  status: "complete",
  structure: "structured",
  table_format: "iceberg",
  current_count: 2,
  size: null,
  columns: null,
  dimensions: null,
  annotations: null,
  fill_pattern: null,
  mime_type: null,
};

jest.mock("@/hooks/use-workspace-objects", () => ({
  useWorkspaceObject: () => ({ data: OBJ, isLoading: false }),
  useObjectData: () => ({ data: { data: FC }, isLoading: false, error: null }),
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
import { useSelectionStore } from "@/lib/store/selection-slice";

// --- Helpers -----------------------------------------------------------------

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

function row(name: string): HTMLElement {
  return screen.getByText(name).closest("tr") as HTMLElement;
}

beforeEach(() => {
  useSelectionStore.setState({ selectedFeatureIds: [], hoveredFeatureId: null });
});

describe("Rows tab selection", () => {
  it("selects the namespaced key the map highlights", () => {
    renderRows();

    fireEvent.click(row("Alpha"));
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "ds-1::f1",
    ]);
  });

  it("toggles namespaced keys with ctrl-click", () => {
    renderRows();

    fireEvent.click(row("Alpha"));
    fireEvent.click(row("Bravo"), { ctrlKey: true });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "ds-1::f1",
      "ds-1::p2",
    ]);

    fireEvent.click(row("Alpha"), { metaKey: true });
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "ds-1::p2",
    ]);
  });

  it("writes a namespaced hover key", () => {
    renderRows();

    fireEvent.mouseEnter(row("Bravo"));
    expect(useSelectionStore.getState().hoveredFeatureId).toBe("ds-1::p2");
    fireEvent.mouseLeave(row("Bravo"));
    expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
  });

  it("highlights a row the map selected", () => {
    useSelectionStore.setState({ selectedFeatureIds: ["ds-1::p2"] });
    renderRows();

    expect(row("Bravo").className).toContain("bg-primary/10");
    expect(row("Alpha").className).not.toContain("bg-primary/10");
  });
});
