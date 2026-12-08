/**
 * CONTRACT — datasetListRenderer (ToolRenderer):
 *
 * match(toolName):
 *   - true when toolName contains "ListWorkspaceDatasets" or
 *     "ListWorkspaceObjects", regardless of result.
 *
 * summary(toolName, result):
 *   - Prefers a "<n> total" count embedded in the text: "<n> datasets in workspace".
 *   - Otherwise counts markdown bullet lines starting with "- **".
 *   - Falls back to "Datasets listed" when neither is present.
 *   - Non-string results are stringified first.
 *
 * detail(toolName, result):
 *   - null when there are no "- **" bullet lines.
 *   - Otherwise renders one row per bullet with the bolded title
 *     (falling back to "Untitled"), and the table name when present
 *     (parsed from "table: <name>]").
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { datasetListRenderer } from "@/components/chat/event-renderers/tool-renderers/dataset-list";

const markdownListing = [
  "Workspace datasets (2 total):",
  "- **Ship Positions** (id: ds-001) [table: ship_positions]",
  "- **Port Calls** (id: ds-002) [table: port_calls]",
].join("\n");

describe("datasetListRenderer.match", () => {
  it("matches ListWorkspaceDatasets and ListWorkspaceObjects tools", () => {
    expect(datasetListRenderer.match("xylem___ListWorkspaceDatasets", null)).toBe(true);
    expect(datasetListRenderer.match("ListWorkspaceObjects", null)).toBe(true);
  });

  it("does not match unrelated tools", () => {
    expect(datasetListRenderer.match("CreatePlan", markdownListing)).toBe(false);
    expect(datasetListRenderer.match("GetDataset", markdownListing)).toBe(false);
  });
});

describe("datasetListRenderer.summary", () => {
  it("uses the '<n> total' count when present", () => {
    expect(datasetListRenderer.summary("ListWorkspaceDatasets", markdownListing)).toBe(
      "2 datasets in workspace",
    );
  });

  it("counts bullet lines when no total count is present", () => {
    const text = "- **A** (id: a)\n- **B** (id: b)\n- **C** (id: c)";
    expect(datasetListRenderer.summary("ListWorkspaceDatasets", text)).toBe(
      "3 datasets in workspace",
    );
  });

  it("prefers the total count over the bullet count when they disagree", () => {
    const text = "5 total\n- **Only One** (id: a)";
    expect(datasetListRenderer.summary("ListWorkspaceDatasets", text)).toBe(
      "5 datasets in workspace",
    );
  });

  it("falls back to 'Datasets listed' for text with no counts or bullets", () => {
    expect(
      datasetListRenderer.summary("ListWorkspaceDatasets", "No datasets found."),
    ).toBe("Datasets listed");
  });

  it("stringifies non-string results and handles null", () => {
    expect(
      datasetListRenderer.summary("ListWorkspaceDatasets", { foo: "bar" }),
    ).toBe("Datasets listed");
    expect(datasetListRenderer.summary("ListWorkspaceDatasets", null)).toBe(
      "Datasets listed",
    );
  });
});

describe("datasetListRenderer.detail", () => {
  it("returns null when there are no bullet lines", () => {
    expect(
      datasetListRenderer.detail("ListWorkspaceDatasets", "No datasets found."),
    ).toBeNull();
    expect(datasetListRenderer.detail("ListWorkspaceDatasets", null)).toBeNull();
  });

  it("renders a row per dataset with title and table name", () => {
    render(<>{datasetListRenderer.detail("ListWorkspaceDatasets", markdownListing)}</>);

    expect(screen.getByText("Ship Positions")).toBeInTheDocument();
    expect(screen.getByText("Port Calls")).toBeInTheDocument();
    expect(screen.getByText("ship_positions")).toBeInTheDocument();
    expect(screen.getByText("port_calls")).toBeInTheDocument();
  });

  it("omits the table label when a bullet has no table", () => {
    const text = "- **Plain Dataset** (id: ds-x)";
    const { container } = render(
      <>{datasetListRenderer.detail("ListWorkspaceDatasets", text)}</>,
    );

    expect(screen.getByText("Plain Dataset")).toBeInTheDocument();
    // The row renders exactly two children: the dot and the title — no table span
    const row = container.querySelector(".flex.items-center");
    expect(row?.childElementCount).toBe(2);
  });

  it("falls back to Untitled for bullets whose title cannot be parsed", () => {
    // starts with "- **" so it is treated as a dataset bullet, but the
    // bold segment never closes so the title regex fails
    const text = "- **unclosed title (id: ds-y)";
    render(<>{datasetListRenderer.detail("ListWorkspaceDatasets", text)}</>);
    expect(screen.getByText("Untitled")).toBeInTheDocument();
  });

  it("ignores non-bullet lines mixed into the listing", () => {
    const text = [
      "Header line",
      "- **Kept** (id: a) [table: kept_tbl]",
      "* not a dataset bullet",
      "some trailing prose",
    ].join("\n");
    render(<>{datasetListRenderer.detail("ListWorkspaceDatasets", text)}</>);

    expect(screen.getByText("Kept")).toBeInTheDocument();
    expect(screen.queryByText(/not a dataset bullet/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Header line/)).not.toBeInTheDocument();
  });
});
