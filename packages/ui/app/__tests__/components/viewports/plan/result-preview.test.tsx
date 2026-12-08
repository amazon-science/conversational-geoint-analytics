/**
 * Tests for components/viewports/plan/result-preview.tsx
 *
 * ResultPreview renders the ACTUAL rows a run produced (names alone are useless
 * to an analyst). It only formats for display — rows come from xylem's
 * dataset-data endpoint as stored. These cover both response shapes (plain rows
 * and a GeoJSON FeatureCollection), the value formatting, the caps, and the
 * loading/error/empty states.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResultPreview } from "@/components/viewports/plan/result-preview";

const mockGetDatasetData = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    workspace: "ws-1",
    xylem: { getDatasetData: (...a: unknown[]) => mockGetDatasetData(...a) },
  }),
}));

function renderPreview(datasetId = "ds-1") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ResultPreview datasetId={datasetId} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("ResultPreview", () => {
  it("shows a loading hint while the rows are being fetched", async () => {
    let resolve!: (v: unknown) => void;
    mockGetDatasetData.mockReturnValue(new Promise((r) => (resolve = r)));
    renderPreview();
    expect(screen.getByText("Loading result…")).toBeInTheDocument();
    resolve({ data: [] });
    await screen.findByText(/no rows to preview/);
  });

  it("shows a fallback when the fetch fails", async () => {
    mockGetDatasetData.mockRejectedValue(new Error("gone"));
    renderPreview();
    expect(
      await screen.findByText("Could not load this result."),
    ).toBeInTheDocument();
  });

  it("renders plain row objects as a table with the dataset's column order", async () => {
    mockGetDatasetData.mockResolvedValue({
      data: [
        { bucket: 2, n: 216 },
        { bucket: 3, n: 87 },
      ],
      pagination: { limit: 100, offset: 0, count: 2, has_more: false },
    });
    renderPreview();
    expect(await screen.findByText("bucket")).toBeInTheDocument();
    expect(screen.getByText("n")).toBeInTheDocument();
    expect(screen.getByText("216")).toBeInTheDocument();
    expect(screen.getByText("2 rows")).toBeInTheDocument();
  });

  it("previews a GeoJSON FeatureCollection's attribute rows", async () => {
    mockGetDatasetData.mockResolvedValue({
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [
          { type: "Feature", properties: { storm: "Ida", cat: 4 }, geometry: null },
          // A feature with no properties must not break the table.
          { type: "Feature", geometry: null },
        ],
      },
    });
    renderPreview();
    expect(await screen.findByText("storm")).toBeInTheDocument();
    expect(screen.getByText("Ida")).toBeInTheDocument();
  });

  it("formats values: floats trimmed, booleans, nulls, and objects", async () => {
    mockGetDatasetData.mockResolvedValue({
      data: [
        {
          ratio: 3.0000000001,
          whole: 7,
          flag: true,
          missing: null,
          nested: { a: 1 },
        },
      ],
    });
    renderPreview();
    expect(await screen.findByText("3")).toBeInTheDocument(); // float noise trimmed
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getByText("true")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument(); // null placeholder
    expect(screen.getByText('{"a":1}')).toBeInTheDocument();
  });

  it("caps rows and columns and says what was trimmed", async () => {
    const wide: Record<string, unknown> = {};
    for (let c = 0; c < 9; c++) wide[`c${c}`] = c;
    mockGetDatasetData.mockResolvedValue({
      data: Array.from({ length: 25 }, () => ({ ...wide })),
      pagination: { limit: 100, offset: 0, count: 25, has_more: false },
    });
    renderPreview();
    // 10 of 25 rows, 6 of 9 columns → both caps reported.
    expect(await screen.findByText(/first 10 of 25 rows/)).toBeInTheDocument();
    expect(screen.getByText(/\+3 more columns/)).toBeInTheDocument();
    expect(screen.getByText("c5")).toBeInTheDocument();
    expect(screen.queryByText("c6")).not.toBeInTheDocument();
  });

  it("says so when the output has no rows", async () => {
    mockGetDatasetData.mockResolvedValue({ data: [] });
    renderPreview();
    expect(
      await screen.findByText("This output has no rows to preview."),
    ).toBeInTheDocument();
  });

  it("handles an unexpected data shape without crashing", async () => {
    mockGetDatasetData.mockResolvedValue({ data: "not rows" });
    renderPreview();
    expect(await screen.findByText(/no rows to preview/)).toBeInTheDocument();
  });
});
