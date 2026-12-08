/**
 * Tests for capability badge rendering in DatasetRow.
 *
 * DatasetRow is not exported, so we reproduce the badge rendering
 * logic using the same capability predicates from @fangorn/core.
 * Predicates DERIVE from source fields (dimensions, fill_pattern,
 * table_format) — there are no wire capability booleans. The predicate
 * derivation contract itself is pinned in @fangorn/core's tests; this
 * suite covers the conditional rendering pattern the real component uses.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import {
  isTemporal,
  isStreaming,
  isManaged,
  isSpatial,
} from "@fangorn/core";
import type { WorkspaceObject } from "@fangorn/core";

// ---------------------------------------------------------------------------
// Minimal badge rendering — mirrors DatasetRow badge section
// ---------------------------------------------------------------------------

function CapabilityBadges({ dataset }: { dataset: WorkspaceObject }) {
  return (
    <div data-testid="badge-row">
      {isTemporal(dataset) && (
        <span data-testid="badge-temporal" title="Temporal">Temporal</span>
      )}
      {isStreaming(dataset) && (
        <span data-testid="badge-streaming" title="Streaming">Streaming</span>
      )}
      {isManaged(dataset) && (
        <span data-testid="badge-managed" title="Managed">Managed</span>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Fixtures — capabilities expressed through SOURCE fields
// ---------------------------------------------------------------------------

function makeDataset(overrides: Partial<WorkspaceObject> = {}): WorkspaceObject {
  return {
    id: "ds-1",
    workspace_id: "ws-1",
    title: "Test Dataset",
    source: "test",
    type: "SPATIAL",
    structure: "structured",
    status: "complete",
    current_count: 10,
    data_expired: false,
    progress: 1,
    parent_dataset_ids: [],
    dimensions: null,
    fill_pattern: null,
    table_format: null,
    ...overrides,
  } as WorkspaceObject;
}

const temporalDims = { temporal: { timezone: "UTC" } } as never;
const spatialDims = { spatial: { crs: "EPSG:4326" } } as never;

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("DatasetRow capability badges", () => {
  it("renders temporal badge when the object has a temporal dimension", () => {
    render(<CapabilityBadges dataset={makeDataset({ dimensions: temporalDims })} />);

    expect(screen.getByTestId("badge-temporal")).toBeInTheDocument();
    expect(screen.getByTitle("Temporal")).toBeInTheDocument();
  });

  it("renders streaming badge when fill_pattern is streaming", () => {
    render(<CapabilityBadges dataset={makeDataset({ fill_pattern: "streaming" })} />);

    expect(screen.getByTestId("badge-streaming")).toBeInTheDocument();
    expect(screen.getByTitle("Streaming")).toBeInTheDocument();
  });

  it("renders managed badge when table_format is iceberg", () => {
    render(<CapabilityBadges dataset={makeDataset({ table_format: "iceberg" })} />);

    expect(screen.getByTestId("badge-managed")).toBeInTheDocument();
    expect(screen.getByTitle("Managed")).toBeInTheDocument();
  });

  it("does not render badges when no source field implies them", () => {
    render(<CapabilityBadges dataset={makeDataset()} />);

    expect(screen.queryByTestId("badge-temporal")).not.toBeInTheDocument();
    expect(screen.queryByTestId("badge-streaming")).not.toBeInTheDocument();
    expect(screen.queryByTestId("badge-managed")).not.toBeInTheDocument();
  });

  it("renders multiple badges simultaneously", () => {
    render(
      <CapabilityBadges
        dataset={makeDataset({
          dimensions: temporalDims,
          fill_pattern: "streaming",
          table_format: "iceberg",
        })}
      />,
    );

    expect(screen.getByTestId("badge-temporal")).toBeInTheDocument();
    expect(screen.getByTestId("badge-streaming")).toBeInTheDocument();
    expect(screen.getByTestId("badge-managed")).toBeInTheDocument();
  });

  it("predicates derive from source fields", () => {
    const allOn = makeDataset({
      dimensions: { ...spatialDims, ...temporalDims } as never,
      fill_pattern: "streaming",
      table_format: "iceberg",
    });

    expect(isSpatial(allOn)).toBe(true);
    expect(isTemporal(allOn)).toBe(true);
    expect(isStreaming(allOn)).toBe(true);
    expect(isManaged(allOn)).toBe(true);

    const bare = makeDataset();
    expect(isSpatial(bare)).toBe(false);
    expect(isTemporal(bare)).toBe(false);
    expect(isStreaming(bare)).toBe(false);
    expect(isManaged(bare)).toBe(false);
  });
});
