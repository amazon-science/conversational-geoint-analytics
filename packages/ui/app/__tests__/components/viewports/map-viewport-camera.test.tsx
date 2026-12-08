/**
 * Contract — chat-driven camera commands on map viewports.
 *
 * `set_map_view` / `fit_to_data` carry no map ID, so exactly one map must
 * consume them: the shared resolved target (active map, else first map in
 * layout order). Which viewport the user last clicked is irrelevant — typing
 * the request into the chat pane makes chat the active viewport, and the
 * camera move must still land.
 */
import React from "react";
import { cleanup, render, screen, act } from "@testing-library/react";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { LayoutNode } from "@/lib/types/viewport-types";

// deck.gl/maplibre are GPU-bound; the camera outcome is observable from the
// map's coordinate readout, so render with inert stand-ins.
jest.mock(
  "kdbush",
  () =>
    class {
      add() {}
      finish() {}
      range() {
        return [];
      }
    },
);
jest.mock("@deck.gl/layers", () => ({
  GeoJsonLayer: class {},
  ScatterplotLayer: class {},
}));
jest.mock("@deck.gl/aggregation-layers", () => ({ HeatmapLayer: class {} }));
jest.mock("@deck.gl/react", () => ({
  DeckGL: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));

type MapViewportComponent = React.ComponentType<{
  id: string;
  state?: Record<string, unknown>;
}>;

let MapViewport: MapViewportComponent;

beforeAll(() => {
  // The module-load WebGL2 probe finds no context in jsdom, which renders the
  // "WebGL is not enabled" fallback instead of a map — stub it before import.
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});

/** chat pane first, then two maps in layout order: map-a, map-b. */
const CHAT_AND_TWO_MAPS: LayoutNode = {
  type: "split",
  id: "root",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    { type: "viewport", id: "chat-1", viewport: "chat" },
    {
      type: "split",
      id: "right",
      direction: "vertical",
      ratio: 0.5,
      children: [
        { type: "viewport", id: "map-a", viewport: "map" },
        { type: "viewport", id: "map-b", viewport: "map" },
      ],
    },
  ],
};

function setLayout(activeViewportId: string | null) {
  useViewportStore.setState({
    layout: JSON.parse(JSON.stringify(CHAT_AND_TWO_MAPS)),
    layoutHydrated: true,
    activeViewportId,
    maximizedViewportId: null,
    floatingViewport: null,
  });
}

function renderMaps(ids: string[]) {
  render(
    <>
      {ids.map((id) => (
        <div key={id} data-testid={`vp-${id}`}>
          <MapViewport id={id} />
        </div>
      ))}
    </>,
  );
}

/** The map's own bottom-left "lat, lon | zN.N" readout. */
function readout(id: string): string {
  return screen.getByTestId(`vp-${id}`).textContent ?? "";
}

const DEFAULT_READOUT = "20.0000, 0.0000 | z2.0";

beforeEach(() => {
  useSelectionStore.setState({ mapView: null });
});

describe("map viewport camera commands", () => {
  it("flies the resolved target map when the chat pane is the active viewport", () => {
    setLayout("chat-1");
    renderMaps(["map-a"]);
    expect(readout("map-a")).toContain(DEFAULT_READOUT);

    act(() => {
      handleUIAction({
        action: "set_map_view",
        params: { longitude: 12.5, latitude: 41.9, zoom: 9 },
      });
    });

    expect(readout("map-a")).toContain("41.9000, 12.5000 | z9.0");
  });

  it("moves exactly one map — the first in layout order — when no map is active", () => {
    setLayout("chat-1");
    renderMaps(["map-a", "map-b"]);

    act(() => {
      handleUIAction({
        action: "set_map_view",
        params: { longitude: -122.4, latitude: 37.8, zoom: 11 },
      });
    });

    expect(readout("map-a")).toContain("37.8000, -122.4000 | z11.0");
    expect(readout("map-b")).toContain(DEFAULT_READOUT);
  });

  it("prefers the active map when a map is the active viewport", () => {
    setLayout("map-b");
    renderMaps(["map-a", "map-b"]);

    act(() => {
      handleUIAction({
        action: "set_map_view",
        params: { longitude: 5, latitude: 45, zoom: 7 },
      });
    });

    expect(readout("map-b")).toContain("45.0000, 5.0000 | z7.0");
    expect(readout("map-a")).toContain(DEFAULT_READOUT);
  });

  it("addresses a fit_to_data command to the resolved target map, which consumes it", () => {
    setLayout("chat-1");
    // Mount only the NON-target map. It must leave a command naming another map
    // alone, which keeps the command itself observable — so this proves one was
    // emitted AND which map it names. (Asserting only "mapView is null" proved
    // nothing: beforeEach already made it null, so deleting fitTargetMapToData
    // entirely still passed.)
    renderMaps(["map-b"]);

    act(() => {
      handleUIAction({ action: "fit_to_data", params: {} });
    });

    expect(useSelectionStore.getState().mapView).toMatchObject({
      viewportId: "map-a",
      longitude: 0,
      latitude: 0,
      zoom: 0,
    });
    expect(readout("map-b")).toContain(DEFAULT_READOUT);

    // Mount the target and IT takes the sentinel: cleared, and never applied as
    // a literal camera (the fit defers until dataset bounds arrive).
    cleanup();
    renderMaps(["map-a"]);

    expect(useSelectionStore.getState().mapView).toBeNull();
    expect(readout("map-a")).toContain(DEFAULT_READOUT);
  });
});
