/**
 * CONTRACT (schema-viewer.tsx):
 *
 * schemaViewerRenderer (ToolRenderer):
 *  - match(toolName): true iff toolName contains "GetDatasetSchema" or
 *    "GetObjectSchema".
 *  - summary(_, result): accepts JSON string or object. A result is a
 *    schema iff it has an array `dimensions.tabular.columns` field. For
 *    schemas, returns
 *    `Schema: "<title|table_name|Dataset>" — N columns`. Otherwise returns
 *    "Schema retrieved".
 *  - detail(_, result): null for non-schema results. For schemas, renders:
 *      - heading: title, or "Dataset" when title is missing
 *      - "spatial" badge iff dimensions.spatial exists
 *      - "temporal" badge iff dimensions.temporal exists
 *      - "Table: <table_name>" line iff table_name present
 *      - a Column/Type table listing every column name and type, only when
 *        columns is non-empty.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

import { schemaViewerRenderer } from "@/components/chat/event-renderers/tool-renderers/schema-viewer";

const fullSchema = {
  id: "sch-1",
  title: "Vessel Tracks",
  table_name: "vessel_tracks",
  dimensions: {
    spatial: { crs: "EPSG:4326" },
    temporal: { time_range: ["2024-01-01", "2024-02-01"] },
    tabular: {
      columns: [
        { name: "mmsi", type: "VARCHAR" },
        { name: "geom", type: "GEOMETRY" },
      ],
    },
  },
};

describe("schemaViewerRenderer", () => {
  describe("match", () => {
    it("matches GetDatasetSchema and GetObjectSchema tool names", () => {
      expect(schemaViewerRenderer.match("XylemGetDatasetSchema", null)).toBe(true);
      expect(schemaViewerRenderer.match("GetObjectSchemaTool", null)).toBe(true);
    });
    it("rejects other tool names", () => {
      expect(schemaViewerRenderer.match("GetDataset", null)).toBe(false);
      expect(schemaViewerRenderer.match("ListSchemas", null)).toBe(false);
    });
  });

  describe("summary", () => {
    it("uses the title and column count", () => {
      expect(schemaViewerRenderer.summary("t", fullSchema)).toBe(
        'Schema: "Vessel Tracks" — 2 columns',
      );
    });

    it("falls back to table_name when title is missing", () => {
      const { title: _title, ...noTitle } = fullSchema;
      expect(schemaViewerRenderer.summary("t", noTitle)).toBe(
        'Schema: "vessel_tracks" — 2 columns',
      );
    });

    it('falls back to "Dataset" when both title and table_name are missing', () => {
      expect(
        schemaViewerRenderer.summary("t", {
          id: "x",
          dimensions: { tabular: { columns: [] } },
        }),
      ).toBe('Schema: "Dataset" — 0 columns');
    });

    it("parses JSON string results", () => {
      expect(schemaViewerRenderer.summary("t", JSON.stringify(fullSchema))).toBe(
        'Schema: "Vessel Tracks" — 2 columns',
      );
    });

    it('returns "Schema retrieved" when columns is missing, non-array, or result unparseable', () => {
      expect(schemaViewerRenderer.summary("t", { id: "x" })).toBe(
        "Schema retrieved",
      );
      // The tabular field is typed loose (LooseTabularInfo) because tool
      // results are unvalidated JSON — an explicit null must not throw.
      expect(
        schemaViewerRenderer.summary("t", { id: "x", dimensions: { tabular: null } }),
      ).toBe("Schema retrieved");
      expect(
        schemaViewerRenderer.summary("t", {
          id: "x",
          dimensions: { tabular: { columns: "not-an-array" } },
        }),
      ).toBe("Schema retrieved");
      expect(schemaViewerRenderer.summary("t", "{{nope")).toBe(
        "Schema retrieved",
      );
      expect(schemaViewerRenderer.summary("t", null)).toBe("Schema retrieved");
    });
  });

  describe("detail", () => {
    it("returns null for non-schema results", () => {
      expect(schemaViewerRenderer.detail("t", { id: "x" })).toBeNull();
      expect(schemaViewerRenderer.detail("t", "bad")).toBeNull();
    });

    it("renders title, badges, table name, and all columns", () => {
      render(<>{schemaViewerRenderer.detail("t", fullSchema)}</>);

      expect(screen.getByText("Vessel Tracks")).toBeInTheDocument();
      expect(screen.getByText("spatial")).toBeInTheDocument();
      expect(screen.getByText("temporal")).toBeInTheDocument();
      expect(screen.getByText("Table: vessel_tracks")).toBeInTheDocument();

      // Column table headers and rows
      expect(
        screen.getByRole("columnheader", { name: "Column" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("columnheader", { name: "Type" }),
      ).toBeInTheDocument();
      expect(screen.getByText("mmsi")).toBeInTheDocument();
      expect(screen.getByText("VARCHAR")).toBeInTheDocument();
      expect(screen.getByText("geom")).toBeInTheDocument();
      expect(screen.getByText("GEOMETRY")).toBeInTheDocument();
    });

    it("omits badges and table name when absent, and falls back to Dataset heading", () => {
      render(
        <>
          {schemaViewerRenderer.detail("t", {
            id: "x",
            dimensions: { tabular: { columns: [{ name: "a", type: "INT" }] } },
          })}
        </>,
      );

      expect(screen.getByText("Dataset")).toBeInTheDocument();
      expect(screen.queryByText("spatial")).not.toBeInTheDocument();
      expect(screen.queryByText("temporal")).not.toBeInTheDocument();
      expect(screen.queryByText(/Table:/)).not.toBeInTheDocument();
      expect(screen.getByText("a")).toBeInTheDocument();
    });

    it("shows only the spatial badge when temporal dimension is missing", () => {
      render(
        <>
          {schemaViewerRenderer.detail("t", {
            id: "x",
            dimensions: { spatial: {}, tabular: { columns: [] } },
          })}
        </>,
      );
      expect(screen.getByText("spatial")).toBeInTheDocument();
      expect(screen.queryByText("temporal")).not.toBeInTheDocument();
    });

    it("renders no column table when columns is empty", () => {
      render(
        <>
          {schemaViewerRenderer.detail("t", {
            id: "x",
            dimensions: { tabular: { columns: [] } },
          })}
        </>,
      );
      expect(screen.queryByRole("table")).not.toBeInTheDocument();
    });
  });
});
