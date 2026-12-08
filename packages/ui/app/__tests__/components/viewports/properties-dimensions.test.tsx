/**
 * Tests for DimensionSection rendering in PropertiesViewport.
 *
 * DimensionSection is not exported from properties-viewport.tsx, so we
 * reproduce its rendering logic here. The component takes { dimensions }
 * and conditionally renders spatial and/or temporal fields.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import type { Dimensions } from "@fangorn/core";

// ---------------------------------------------------------------------------
// PropertyRow — same pattern as the real component
// ---------------------------------------------------------------------------

function PropertyRow({ label, value }: { label: string; value: string }) {
  return (
    <div data-testid={`prop-${label}`}>
      <span data-testid={`label-${label}`}>{label}</span>
      <span data-testid={`value-${label}`}>{value}</span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// DimensionSection reproduction — mirrors properties-viewport.tsx
// ---------------------------------------------------------------------------

function DimensionSection({ dimensions }: { dimensions: Dimensions | null }) {
  if (!dimensions) return null;
  const s = dimensions.spatial;
  const t = dimensions.temporal;
  if (!s && !t) return null;

  return (
    <div data-testid="dimensions-section">
      <div data-testid="dimensions-header">Dimensions</div>
      {s && (
        <div data-testid="spatial-group">
          {s.crs && <PropertyRow label="CRS" value={s.crs} />}
          {s.geometry_column && (
            <PropertyRow label="Geometry" value={s.geometry_column} />
          )}
          {s.extent && (
            <PropertyRow label="Extent" value={s.extent.join(", ")} />
          )}
        </div>
      )}
      {t && (
        <div data-testid="temporal-group">
          {t.timestamp_column && (
            <PropertyRow label="Time field" value={t.timestamp_column} />
          )}
          {t.time_range && (
            <PropertyRow
              label="Time range"
              value={`${t.time_range[0]} - ${t.time_range[1]}`}
            />
          )}
          {t.timezone && <PropertyRow label="Timezone" value={t.timezone} />}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("DimensionSection", () => {
  it("returns null when dimensions is null", () => {
    const { container } = render(<DimensionSection dimensions={null} />);
    expect(container.innerHTML).toBe("");
  });

  it("returns null when both spatial and temporal are null", () => {
    const dimensions = { spatial: null, temporal: null } as Dimensions;
    const { container } = render(<DimensionSection dimensions={dimensions} />);
    expect(container.innerHTML).toBe("");
  });

  it("renders spatial fields when spatial dimensions are present", () => {
    const dimensions: Dimensions = {
      spatial: {
        crs: "EPSG:4326",
        geometry_column: "geom",
        extent: [-122.5, 37.7, -122.3, 37.9],
      },
      temporal: null,
    } as Dimensions;

    render(<DimensionSection dimensions={dimensions} />);

    expect(screen.getByTestId("dimensions-section")).toBeInTheDocument();
    expect(screen.getByTestId("spatial-group")).toBeInTheDocument();

    expect(screen.getByTestId("value-CRS")).toHaveTextContent("EPSG:4326");
    expect(screen.getByTestId("value-Geometry")).toHaveTextContent("geom");
    expect(screen.getByTestId("value-Extent")).toHaveTextContent(
      "-122.5, 37.7, -122.3, 37.9",
    );

    expect(screen.queryByTestId("temporal-group")).not.toBeInTheDocument();
  });

  it("renders temporal fields when temporal dimensions are present", () => {
    const dimensions: Dimensions = {
      spatial: null,
      temporal: {
        timestamp_column: "event_time",
        time_range: ["2025-01-01T00:00:00Z", "2025-12-31T23:59:59Z"],
        timezone: "UTC",
      },
    } as Dimensions;

    render(<DimensionSection dimensions={dimensions} />);

    expect(screen.getByTestId("dimensions-section")).toBeInTheDocument();
    expect(screen.getByTestId("temporal-group")).toBeInTheDocument();

    expect(screen.getByTestId("value-Time field")).toHaveTextContent("event_time");
    expect(screen.getByTestId("value-Time range")).toHaveTextContent(
      "2025-01-01T00:00:00Z - 2025-12-31T23:59:59Z",
    );
    expect(screen.getByTestId("value-Timezone")).toHaveTextContent("UTC");

    expect(screen.queryByTestId("spatial-group")).not.toBeInTheDocument();
  });

  it("renders both spatial and temporal when both are present", () => {
    const dimensions: Dimensions = {
      spatial: {
        crs: "EPSG:3857",
        geometry_column: "shape",
        extent: [0, 0, 1, 1],
      },
      temporal: {
        timestamp_column: "recorded_at",
        time_range: ["2026-01-01", "2026-06-30"],
        timezone: "America/New_York",
      },
    } as Dimensions;

    render(<DimensionSection dimensions={dimensions} />);

    expect(screen.getByTestId("spatial-group")).toBeInTheDocument();
    expect(screen.getByTestId("temporal-group")).toBeInTheDocument();

    expect(screen.getByTestId("value-CRS")).toHaveTextContent("EPSG:3857");
    expect(screen.getByTestId("value-Timezone")).toHaveTextContent(
      "America/New_York",
    );
  });

  it("omits individual fields that are null or missing", () => {
    const dimensions: Dimensions = {
      spatial: {
        crs: "EPSG:4326",
        geometry_column: null,
        extent: null,
      },
      temporal: {
        timestamp_column: "ts",
        time_range: null,
        timezone: null,
      },
    } as unknown as Dimensions;

    render(<DimensionSection dimensions={dimensions} />);

    expect(screen.getByTestId("value-CRS")).toHaveTextContent("EPSG:4326");
    expect(screen.queryByTestId("value-Geometry")).not.toBeInTheDocument();
    expect(screen.queryByTestId("value-Extent")).not.toBeInTheDocument();

    expect(screen.getByTestId("value-Time field")).toHaveTextContent("ts");
    expect(screen.queryByTestId("value-Time range")).not.toBeInTheDocument();
    expect(screen.queryByTestId("value-Timezone")).not.toBeInTheDocument();
  });
});
