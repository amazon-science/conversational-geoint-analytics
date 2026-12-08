/**
 * PropertiesViewport contract (components/viewports/properties-viewport.tsx)
 *
 * Renders an inspector panel driven by the selection store:
 *
 * Header:
 *  - Feature selected (selectedFeatureIds[0]) AND a focused dataset
 *    -> "Feature: <featureId>"
 *  - Focused dataset only -> "Dataset"
 *  - Nothing focused -> "Properties"
 *
 * Body — no selection:
 *  - Empty state "Select a feature or dataset to inspect."
 *
 * Body — feature mode (uses useObjectData(datasetId)):
 *  - While loading -> spinner only.
 *  - Data missing / not a FeatureCollection / no matching feature
 *    -> "Feature not found."
 *  - Feature matched by top-level `id`, falling back to `properties.id`
 *    when the top-level id is missing or "" (resolveFeatureId, as the map
 *    resolves it; matching is String()-coerced).
 *  - Geometry type badge shown when feature.geometry exists.
 *  - One row per property; values formatted:
 *      null/undefined -> "—"
 *      object with "type" key -> that type string (e.g. geometry)
 *      other object -> compact JSON
 *      primitives -> String(value)
 *  - Feature with no properties -> "No properties on this feature."
 *
 * Body — dataset mode (uses useWorkspaceObject(datasetId)):
 *  - While loading -> spinner only; missing object -> empty body.
 *  - Header badge: "<structure ?? type> Object" (structure preferred).
 *  - Always renders ID, Status, Rows; Title/Description/Source only when set.
 *  - Capabilities section lists chips only for true capability flags;
 *    section absent when capabilities is undefined.
 *  - Dimensions section: spatial (CRS/Geometry/Extent) and temporal
 *    (Time field/Time range/Timezone) rows only for present values;
 *    whole section absent when dimensions is null or both parts empty.
 *  - Annotations section renders "namespace:key" (or bare key) -> value
 *    rows; absent when annotations empty or undefined.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockUseObjectData = jest.fn();
const mockUseWorkspaceObject = jest.fn();

jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: (id: string | null) => mockUseObjectData(id),
  useWorkspaceObject: (id: string | null) => mockUseWorkspaceObject(id),
}));

import { PropertiesViewport } from "@/components/viewports/properties-viewport";
import { useSelectionStore } from "@/lib/store/selection-slice";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const FC = {
  type: "FeatureCollection",
  features: [
    {
      type: "Feature",
      id: "f1",
      geometry: { type: "Point", coordinates: [-122.4, 37.8] },
      properties: {
        name: "Alpha",
        count: 42,
        empty: null,
        nested: { a: 1 },
        geom_like: { type: "LineString" },
      },
    },
    {
      type: "Feature",
      geometry: null,
      properties: { id: "prop-only", label: "ByPropId" },
    },
    {
      type: "Feature",
      id: 7,
      geometry: null,
      properties: null,
    },
    {
      type: "Feature",
      id: "",
      geometry: null,
      properties: { id: "blank-top", label: "ByBlankTopId" },
    },
  ],
};

const FULL_DATASET = {
  id: "ds-1",
  type: "dataset",
  structure: "Vector",
  title: "Ship Tracks",
  description: "AIS positions",
  status: "COMPLETE",
  current_count: 1234,
  source: "roots-ais",
  dimensions: {
    spatial: {
      crs: "EPSG:4326",
      geometry_column: "geom",
      extent: [-10, -5, 10, 5],
    },
    temporal: {
      timestamp_column: "ts",
      time_range: ["2026-01-01", "2026-02-01"],
      timezone: "UTC",
    },
  },
  annotations: [
    { key: "owner", value: "analyst-1", namespace: "fangorn" },
    { key: "note", value: undefined },
  ],
};

function focusDataset(id = "ds-1") {
  useSelectionStore.setState({ focus: { kind: "dataset", datasetId: id } });
}

function selectFeature(featureId: string, datasetId = "ds-1") {
  useSelectionStore.setState({
    focus: { kind: "feature", featureId, datasetId },
    selectedFeatureIds: [featureId],
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  useSelectionStore.setState({ focus: null, selectedFeatureIds: [] });
  mockUseObjectData.mockReturnValue({ data: undefined, isLoading: false });
  mockUseWorkspaceObject.mockReturnValue({ data: undefined, isLoading: false });
});

// ---------------------------------------------------------------------------
// Empty / header states
// ---------------------------------------------------------------------------

describe("PropertiesViewport — empty state", () => {
  it("shows the placeholder and 'Properties' header when nothing is focused", () => {
    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Properties")).toBeInTheDocument();
    expect(
      screen.getByText("Select a feature or dataset to inspect."),
    ).toBeInTheDocument();
  });

  it("selected feature without a focused dataset still shows the placeholder", () => {
    // A feature id alone (e.g. focus moved to a chat) must not enter feature mode.
    useSelectionStore.setState({
      focus: { kind: "chat", chatId: "c1" },
      selectedFeatureIds: ["f1"],
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Properties")).toBeInTheDocument();
    expect(
      screen.getByText("Select a feature or dataset to inspect."),
    ).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Feature mode
// ---------------------------------------------------------------------------

describe("PropertiesViewport — feature mode", () => {
  it("shows a spinner while feature data loads", () => {
    selectFeature("f1");
    mockUseObjectData.mockReturnValue({ data: undefined, isLoading: true });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature: f1")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(screen.queryByText("Feature not found.")).not.toBeInTheDocument();
  });

  it("requests data for the focused dataset", () => {
    selectFeature("f1", "ds-9");
    mockUseObjectData.mockReturnValue({ data: undefined, isLoading: true });

    render(<PropertiesViewport id="vp-1" />);

    expect(mockUseObjectData).toHaveBeenCalledWith("ds-9");
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
  });

  it("shows 'Feature not found.' when data is missing", () => {
    selectFeature("f1");
    mockUseObjectData.mockReturnValue({ data: undefined, isLoading: false });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature not found.")).toBeInTheDocument();
  });

  it("shows 'Feature not found.' when data is not a FeatureCollection", () => {
    selectFeature("f1");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: { type: "Feature", features: [] } },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature not found.")).toBeInTheDocument();
  });

  it("shows 'Feature not found.' when no feature matches the id", () => {
    selectFeature("nope");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: FC },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature not found.")).toBeInTheDocument();
  });

  it("renders geometry type badge and formatted property rows for a matched feature", () => {
    selectFeature("f1");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: FC },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature: f1")).toBeInTheDocument();
    // Geometry badge
    expect(screen.getByText("Point")).toBeInTheDocument();
    // Primitive values
    expect(screen.getByText("name")).toBeInTheDocument();
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText("count")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
    // null -> em dash
    expect(screen.getByText("empty")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
    // plain object -> compact JSON
    expect(screen.getByText('{"a":1}')).toBeInTheDocument();
    // object with "type" key -> just the type
    expect(screen.getByText("LineString")).toBeInTheDocument();
    expect(screen.queryByText("Feature not found.")).not.toBeInTheDocument();
  });

  it("falls back to properties.id when the feature has no top-level id", () => {
    selectFeature("prop-only");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: FC },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("ByPropId")).toBeInTheDocument();
    // No geometry on this feature -> no geometry badge section
    expect(screen.queryByTestId("lucide-globe")).not.toBeInTheDocument();
  });

  it("falls back to properties.id when the top-level id is empty, as the map does", () => {
    selectFeature("ds-1::blank-top");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: FC },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Feature: blank-top")).toBeInTheDocument();
    expect(screen.getByText("ByBlankTopId")).toBeInTheDocument();
  });

  it("matches numeric ids via string coercion and shows empty-properties message", () => {
    selectFeature("7");
    mockUseObjectData.mockReturnValue({
      data: { dataset_id: "ds-1", data: FC },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(
      screen.getByText("No properties on this feature."),
    ).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Dataset mode
// ---------------------------------------------------------------------------

describe("PropertiesViewport — dataset mode", () => {
  it("shows a spinner while the object loads", () => {
    focusDataset();
    mockUseWorkspaceObject.mockReturnValue({ data: undefined, isLoading: true });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Dataset")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
  });

  it("renders nothing in the body when the object is missing", () => {
    focusDataset();
    mockUseWorkspaceObject.mockReturnValue({
      data: undefined,
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Dataset")).toBeInTheDocument();
    expect(screen.queryByText("ID")).not.toBeInTheDocument();
    expect(screen.queryByTestId("lucide-loader2")).not.toBeInTheDocument();
  });

  it("renders full metadata: badge, rows, capabilities, dimensions, annotations", () => {
    focusDataset();
    mockUseWorkspaceObject.mockReturnValue({
      data: FULL_DATASET,
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(mockUseWorkspaceObject).toHaveBeenCalledWith("ds-1");

    // Structure preferred over type; spatial icon (globe) shown
    expect(screen.getByText("Vector Object")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-globe")).toBeInTheDocument();
    expect(screen.queryByTestId("lucide-table2")).not.toBeInTheDocument();

    // Core rows
    expect(screen.getByText("ID")).toBeInTheDocument();
    expect(screen.getByText("ds-1")).toBeInTheDocument();
    expect(screen.getByText("Ship Tracks")).toBeInTheDocument();
    expect(screen.getByText("AIS positions")).toBeInTheDocument();
    expect(screen.getByText("COMPLETE")).toBeInTheDocument();
    expect(screen.getByText("1234")).toBeInTheDocument();
    expect(screen.getByText("roots-ais")).toBeInTheDocument();

    // Capability chips — derived from source fields (dimensions →
    // Spatial/Temporal; structure "Vector" is neither structured nor blob,
    // so no Queryable/Processable; no iceberg/streaming fill).
    expect(screen.getByText("Capabilities")).toBeInTheDocument();
    expect(screen.getByText("Spatial")).toBeInTheDocument();
    expect(screen.getByText("Temporal")).toBeInTheDocument();
    expect(screen.queryByText("Processable")).not.toBeInTheDocument();
    expect(screen.queryByText("Queryable")).not.toBeInTheDocument();
    expect(screen.queryByText("Managed")).not.toBeInTheDocument();
    expect(screen.queryByText("Streaming")).not.toBeInTheDocument();

    // Dimensions
    expect(screen.getByText("Dimensions")).toBeInTheDocument();
    expect(screen.getByText("EPSG:4326")).toBeInTheDocument();
    expect(screen.getByText("geom")).toBeInTheDocument();
    expect(screen.getByText("-10, -5, 10, 5")).toBeInTheDocument();
    expect(screen.getByText("ts")).toBeInTheDocument();
    expect(screen.getByText("2026-01-01 - 2026-02-01")).toBeInTheDocument();
    expect(screen.getByText("UTC")).toBeInTheDocument();

    // Annotations — namespaced key and undefined value -> empty string
    expect(screen.getByText("Annotations")).toBeInTheDocument();
    expect(screen.getByText("fangorn:owner")).toBeInTheDocument();
    expect(screen.getByText("analyst-1")).toBeInTheDocument();
    expect(screen.getByText("note")).toBeInTheDocument();
  });

  it("renders a minimal non-spatial object: type fallback, table icon, no optional sections", () => {
    focusDataset("ds-min");
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-min",
        type: "table",
        structure: "structured",
        title: null,
        description: null,
        status: "PENDING",
        current_count: 0,
        source: null,
        dimensions: null,
        annotations: [],
      },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    // structured, non-spatial -> table icon
    expect(screen.getByText("structured Object")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-table2")).toBeInTheDocument();
    expect(screen.queryByTestId("lucide-globe")).not.toBeInTheDocument();

    expect(screen.getByText("PENDING")).toBeInTheDocument();
    expect(screen.getByText("0")).toBeInTheDocument();

    // Optional rows absent
    expect(screen.queryByText("Title")).not.toBeInTheDocument();
    expect(screen.queryByText("Description")).not.toBeInTheDocument();
    expect(screen.queryByText("Source")).not.toBeInTheDocument();

    // Structure is identity, not a pill: with no semantic/lifecycle
    // capabilities the section shows the structural fallback text.
    expect(screen.getByText("Tabular data")).toBeInTheDocument();
    expect(screen.queryByText("Queryable")).not.toBeInTheDocument();
    expect(screen.queryByText("Spatial")).not.toBeInTheDocument();

    // Dimensions null and annotations empty -> sections absent
    expect(screen.queryByText("Dimensions")).not.toBeInTheDocument();
    expect(screen.queryByText("Annotations")).not.toBeInTheDocument();
  });

  it("shows an empty capabilities section for an object with no derivable capabilities", () => {
    focusDataset("ds-bare");
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-bare",
        type: "dataset",
        status: "COMPLETE",
        current_count: 3,
      },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("dataset Object")).toBeInTheDocument();
    // No dimensions -> non-spatial branch -> table icon
    expect(screen.getByTestId("lucide-table2")).toBeInTheDocument();
    // Section header renders; no pills derive from a bare object.
    expect(screen.getByText("Capabilities")).toBeInTheDocument();
    for (const pill of ["Spatial", "Temporal", "Queryable", "Managed", "Streaming", "Processable"]) {
      expect(screen.queryByText(pill)).not.toBeInTheDocument();
    }
  });

  it("shows the dimensions section when only spatial is present", () => {
    focusDataset("ds-spatial-only");
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-spatial-only",
        type: "dataset",
        status: "COMPLETE",
        current_count: 1,
        dimensions: {
          spatial: { crs: "EPSG:3857", geometry_column: null, extent: null },
          temporal: null,
        },
      },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    // Section renders even though temporal is missing (spatial alone suffices)
    expect(screen.getByText("Dimensions")).toBeInTheDocument();
    expect(screen.getByText("CRS")).toBeInTheDocument();
    expect(screen.getByText("EPSG:3857")).toBeInTheDocument();
    // Absent spatial sub-values and the whole temporal block are omitted
    expect(screen.queryByText("Geometry")).not.toBeInTheDocument();
    expect(screen.queryByText("Extent")).not.toBeInTheDocument();
    expect(screen.queryByText("Time field")).not.toBeInTheDocument();
    expect(screen.queryByText("Timezone")).not.toBeInTheDocument();
  });

  it("shows the dimensions section when only temporal is present", () => {
    focusDataset("ds-temporal-only");
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-temporal-only",
        type: "dataset",
        status: "COMPLETE",
        current_count: 1,
        dimensions: {
          spatial: null,
          temporal: {
            timestamp_column: "event_ts",
            time_range: null,
            timezone: null,
          },
        },
      },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.getByText("Dimensions")).toBeInTheDocument();
    expect(screen.getByText("Time field")).toBeInTheDocument();
    expect(screen.getByText("event_ts")).toBeInTheDocument();
    expect(screen.queryByText("CRS")).not.toBeInTheDocument();
    expect(screen.queryByText("Time range")).not.toBeInTheDocument();
  });

  it("hides the dimensions section when both spatial and temporal are absent", () => {
    focusDataset("ds-dim");
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-dim",
        type: "dataset",
        status: "COMPLETE",
        current_count: 1,
        dimensions: { spatial: null, temporal: null },
      },
      isLoading: false,
    });

    render(<PropertiesViewport id="vp-1" />);

    expect(screen.queryByText("Dimensions")).not.toBeInTheDocument();
  });
});
