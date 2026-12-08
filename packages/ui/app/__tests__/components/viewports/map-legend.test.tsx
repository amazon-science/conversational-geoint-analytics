/**
 * Contract under test — components/viewports/map-legend.tsx
 *
 * MapLegend renders nothing without colored layers; otherwise a "Map legend"
 * region with one block per layer: the color field, then each legend entry's
 * label and feature count.
 */
import { render, screen, within } from "@testing-library/react";
import { MapLegend } from "@/components/viewports/map-legend";
import { buildCategoryColorScale } from "@/lib/map/category-colors";

describe("MapLegend", () => {
  it("renders nothing when no layer is colored", () => {
    const { container } = render(<MapLegend layers={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("lists each value with its count, then Other and missing", () => {
    const values = [...Array(10).keys()].map(String).concat(["0", null] as never[]);
    const scale = buildCategoryColorScale("cluster_id", values);

    render(<MapLegend layers={[{ datasetId: "ds-1", label: "ds-1", scale }]} />);

    const legend = screen.getByRole("region", { name: "Map legend" });
    expect(within(legend).getByText("cluster_id")).toBeInTheDocument();
    const items = within(legend).getAllByRole("listitem").map((li) => li.textContent);
    expect(items[0]).toBe("02");
    expect(items).toContain("Other (1 value)1");
    expect(items.at(-1)).toBe("(missing)1");
  });

  it("shows one block per colored layer", () => {
    const a = buildCategoryColorScale("kind", ["x"]);
    const b = buildCategoryColorScale("region", ["y"]);

    render(
      <MapLegend
        layers={[
          { datasetId: "ds-a", label: "ds-a", scale: a },
          { datasetId: "ds-b", label: "ds-b", scale: b },
        ]}
      />,
    );

    expect(screen.getByText("kind")).toBeInTheDocument();
    expect(screen.getByText("region")).toBeInTheDocument();
  });
});
