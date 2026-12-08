/**
 * The map's Layers panel: every control writes THIS map's own
 * MapViewportStateV1, and the rows reflect it back.
 */

import React from "react";
import { render, screen, cleanup, fireEvent } from "@testing-library/react";
import { MapLayersPanel } from "@/components/viewports/map-layers-panel";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import type { LayoutNode, MapLayerV1 } from "@/lib/types/viewport-types";

jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: (id: string) => ({
    data: {
      is_spatial: true,
      metadata: { title: id === "ds-a" ? "Normal traffic" : "Anomalous tracks" },
      data: {
        type: "FeatureCollection",
        features: [
          {
            type: "Feature",
            properties: { mmsi: "1", vessel: "A", geometry: "x" },
            geometry: { type: "Point", coordinates: [0, 0] },
          },
        ],
      },
    },
  }),
}));

function seed(layers: MapLayerV1[]) {
  const layout: LayoutNode = {
    type: "viewport",
    id: "map-a",
    viewport: "map",
    state: {
      mapState: { schemaVersion: 1, layers, camera: { longitude: 0, latitude: 0, zoom: 2 } },
    },
  };
  useViewportStore.setState({ layout, layoutHydrated: true, activeViewportId: "map-a" });
}

function layers(): MapLayerV1[] {
  return readMapState(useViewportStore.getState().layout).layers;
}

/** The panel bound to the live store, like the map viewport renders it. */
function Bound() {
  const node = useViewportStore((s) => s.layout);
  return (
    <MapLayersPanel
      viewportId="map-a"
      layers={readMapState(node).layers}
      autoColorOf={() => [95, 138, 111, 180]}
    />
  );
}

const TWO: MapLayerV1[] = [
  { datasetId: "ds-a", style: "points" },
  { datasetId: "ds-b", style: "points" },
];

afterEach(cleanup);

describe("MapLayersPanel", () => {
  it("lists each layer by its dataset title", () => {
    seed(TWO);
    render(<Bound />);
    expect(screen.getByText("Normal traffic")).toBeTruthy();
    expect(screen.getByText("Anomalous tracks")).toBeTruthy();
  });

  it("toggles a layer hidden and visible without removing it", () => {
    seed(TWO);
    render(<Bound />);
    const box = screen.getByLabelText("Show layer Normal traffic");
    fireEvent.click(box);
    expect(layers()).toEqual([
      { datasetId: "ds-a", style: "points", visible: false },
      { datasetId: "ds-b", style: "points" },
    ]);
    fireEvent.click(screen.getByLabelText("Show layer Normal traffic"));
    expect(layers()[0]).toEqual({ datasetId: "ds-a", style: "points" });
  });

  it("sets color, opacity and size, and resets them", () => {
    seed(TWO);
    render(<Bound />);
    fireEvent.change(screen.getByLabelText("Color of layer Anomalous tracks"), {
      target: { value: "#e41a1c" },
    });
    fireEvent.click(screen.getByLabelText("Style layer Anomalous tracks"));
    fireEvent.change(screen.getByLabelText("Opacity"), { target: { value: "0.25" } });
    fireEvent.change(screen.getByLabelText("Size"), { target: { value: "6" } });
    expect(layers()[1]).toEqual({
      datasetId: "ds-b",
      style: "points",
      color: "#e41a1c",
      opacity: 0.25,
      width: 6,
    });

    fireEvent.click(screen.getByText("Reset color, opacity and size"));
    expect(layers()[1]).toEqual({ datasetId: "ds-b", style: "points" });
  });

  it("switches style and colors by a column, offering only real columns", () => {
    seed(TWO);
    render(<Bound />);
    fireEvent.click(screen.getByLabelText("Style layer Normal traffic"));

    const colorBy = screen.getByLabelText("Color by") as HTMLSelectElement;
    const offered = Array.from(colorBy.options).map((o) => o.value);
    expect(offered).toEqual(["", "mmsi", "vessel"]);

    fireEvent.change(colorBy, { target: { value: "vessel" } });
    expect(layers()[0].style).toBe("points:color=vessel");

    fireEvent.change(screen.getByLabelText("Style"), { target: { value: "boundaries" } });
    expect(layers()[0].style).toBe("boundaries:color=vessel");

    // The heatmap ignores color-by, so choosing it drops the column.
    fireEvent.change(screen.getByLabelText("Style"), { target: { value: "heatmap" } });
    expect(layers()[0].style).toBe("heatmap");

    // Coloring a heatmap layer by a column switches it back to points.
    fireEvent.change(screen.getByLabelText("Color by"), { target: { value: "mmsi" } });
    expect(layers()[0].style).toBe("points:color=mmsi");

    fireEvent.change(screen.getByLabelText("Color by"), { target: { value: "" } });
    expect(layers()[0].style).toBe("points");
  });

  it("labels a layer from a column and removes the labels", () => {
    seed(TWO);
    render(<Bound />);
    fireEvent.click(screen.getByLabelText("Style layer Normal traffic"));
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "mmsi" } });
    expect(layers()[0]).toEqual({ datasetId: "ds-a", style: "points", labelField: "mmsi" });
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "" } });
    expect(layers()[0]).toEqual({ datasetId: "ds-a", style: "points" });
  });

  it("reorders up and down, with the ends disabled", () => {
    seed(TWO);
    render(<Bound />);
    expect((screen.getByLabelText("Move layer Normal traffic up") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByLabelText("Move layer Anomalous tracks down") as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByLabelText("Move layer Normal traffic down"));
    expect(layers().map((l) => l.datasetId)).toEqual(["ds-b", "ds-a"]);
    fireEvent.click(screen.getByLabelText("Move layer Normal traffic up"));
    expect(layers().map((l) => l.datasetId)).toEqual(["ds-a", "ds-b"]);
  });

  it("hides all except one, then shows all again", () => {
    seed(TWO);
    render(<Bound />);
    fireEvent.click(screen.getByLabelText("Show only layer Anomalous tracks"));
    expect(layers().map((l) => l.visible !== false)).toEqual([false, true]);

    fireEvent.click(screen.getByText("Show all"));
    expect(layers()).toEqual(TWO);
  });

  it("removes one layer, and removes all", () => {
    seed(TWO);
    render(<Bound />);
    fireEvent.click(screen.getByLabelText("Remove layer Normal traffic"));
    expect(layers().map((l) => l.datasetId)).toEqual(["ds-b"]);

    fireEvent.click(screen.getByText("Remove all"));
    expect(layers()).toEqual([]);
  });
});
