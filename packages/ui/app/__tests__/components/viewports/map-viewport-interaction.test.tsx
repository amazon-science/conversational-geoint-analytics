/**
 * Contract — pick interaction on map viewports (the "map point hover" fix).
 *
 * map-viewport.tsx wires three handlers onto DeckGL. This suite exercises the
 * behaviour the fix introduced, none of which the camera suite touches:
 *
 *  - onClick / onHover derive the dataset id from the picked layer id
 *    ("dataset-<id>" → "<id>") and write a DATASET-NAMESPACED selection key
 *    ("<id>::<featureId>"), so a feature id that collides across datasets
 *    can't cross-select. Empty picks clear; unresolvable ids warn.
 *  - getTooltip renders up to five non-geometry properties of the picked
 *    feature, truncating long values, and is suppressed while drawing.
 *
 * deck.gl/maplibre are GPU-bound, so DeckGL is replaced with a stand-in that
 * captures the props it is handed; the handlers are then invoked directly with
 * synthetic PickingInfo. That is the only way to reach handler logic in jsdom.
 */
import React from "react";
import { cleanup, render, act } from "@testing-library/react";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";

// GPU-bound deps — inert stand-ins (mirrors map-viewport-camera.test.tsx).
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
jest.mock("react-map-gl/maplibre", () => ({ Map: () => null }));

// Capture the props DeckGL is rendered with so the handlers can be invoked.
// Must be prefixed "mock" to satisfy jest's out-of-scope reference guard.
type Tooltip = { html: string; style?: Record<string, unknown> } | null;
interface DeckProps {
  onClick?: (info: unknown) => void;
  onHover?: (info: unknown) => void;
  getTooltip?: (info: unknown) => Tooltip;
  children?: React.ReactNode;
}
const mockDeckPropsHolder: { current: DeckProps } = { current: {} };
jest.mock("@deck.gl/react", () => ({
  DeckGL: (props: DeckProps) => {
    mockDeckPropsHolder.current = props;
    return <div>{props.children}</div>;
  },
}));

type MapViewportComponent = React.ComponentType<{
  id: string;
  state?: Record<string, unknown>;
}>;

let MapViewport: MapViewportComponent;

beforeAll(() => {
  // The module-load WebGL2 probe finds no context in jsdom and would render
  // the "WebGL is not enabled" fallback instead of a map — stub it first.
  HTMLCanvasElement.prototype.getContext = (() => ({})) as never;
  MapViewport = require("@/components/viewports/map-viewport").MapViewport;
});

/** Build a synthetic deck.gl PickingInfo. */
function pick(
  object: Record<string, unknown> | null,
  layerId?: string,
): Record<string, unknown> {
  return { object, layer: layerId ? { id: layerId } : undefined };
}

function renderMap() {
  render(<MapViewport id="map-1" />);
  return mockDeckPropsHolder.current;
}

beforeEach(() => {
  useSelectionStore.setState({ selectedFeatureIds: [], hoveredFeatureId: null });
  // "select" (the default) means not drawing, so picks flow to selection.
  useAnnotationsStore.setState({ activeDrawMode: "select", drawingInProgress: null });
  mockDeckPropsHolder.current = {};
});

afterEach(cleanup);

describe("map pick → click selection", () => {
  it("namespaces the selection key with the picked layer's dataset id", () => {
    const deck = renderMap();

    act(() => {
      deck.onClick?.(pick({ id: "70540" }, "dataset-cedar-bb2818e3f49d"));
    });

    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "cedar-bb2818e3f49d::70540",
    ]);
  });

  it("resolves the feature id from properties.id when no top-level id exists", () => {
    const deck = renderMap();

    act(() => {
      deck.onClick?.(pick({ properties: { id: "fallback" } }, "dataset-ds-a"));
    });

    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
      "ds-a::fallback",
    ]);
  });

  it("clears the selection when the click hits empty map", () => {
    useSelectionStore.setState({ selectedFeatureIds: ["ds-a::1"] });
    const deck = renderMap();

    act(() => {
      deck.onClick?.(pick(null));
    });

    expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]);
  });

  it("warns and does not change selection for a feature with no resolvable id", () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    useSelectionStore.setState({ selectedFeatureIds: ["ds-a::keep"] });
    const deck = renderMap();

    act(() => {
      deck.onClick?.(pick({ properties: { name: "no id here" } }, "dataset-ds-a"));
    });

    // Selection is untouched — the pick produced no key to select.
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["ds-a::keep"]);
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });
});

describe("map pick → hover highlight", () => {
  it("namespaces the hovered key with the picked layer's dataset id", () => {
    const deck = renderMap();

    act(() => {
      deck.onHover?.(pick({ id: "70540" }, "dataset-cedar-bb2818e3f49d"));
    });

    expect(useSelectionStore.getState().hoveredFeatureId).toBe(
      "cedar-bb2818e3f49d::70540",
    );
  });

  it("clears the hover when the cursor leaves all features", () => {
    useSelectionStore.setState({ hoveredFeatureId: "ds-a::1" });
    const deck = renderMap();

    act(() => {
      deck.onHover?.(pick(null));
    });

    expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
  });

  it("warns and clears the hover for a feature with no resolvable id", () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    useSelectionStore.setState({ hoveredFeatureId: "ds-a::1" });
    const deck = renderMap();

    act(() => {
      deck.onHover?.(pick({ properties: { name: "anon" } }, "dataset-ds-a"));
    });

    expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });
});

describe("map tooltip", () => {
  it("returns null when nothing is picked", () => {
    const deck = renderMap();
    expect(deck.getTooltip?.(pick(null))).toBeNull();
  });

  it("returns null for a feature with no resolvable id", () => {
    const deck = renderMap();
    expect(
      deck.getTooltip?.(pick({ properties: { name: "anon" } }, "dataset-ds-a")),
    ).toBeNull();
  });

  it("renders picked-feature properties as html", () => {
    const deck = renderMap();

    const tip = deck.getTooltip?.(
      pick(
        { id: "70540", properties: { id: "70540", name: "Penrose", magnitude: 4.2 } },
        "dataset-ds-a",
      ),
    );

    expect(tip).not.toBeNull();
    expect(tip?.html).toContain("<b>name</b>: Penrose");
    expect(tip?.html).toContain("<b>magnitude</b>: 4.2");
  });

  it("excludes geometry keys and null values, and caps at five entries", () => {
    const deck = renderMap();

    const tip = deck.getTooltip?.(
      pick(
        {
          id: "x",
          properties: {
            id: "x",
            geometry: { type: "Point" },
            __geometry_json: "{...}",
            empty: null,
            a: 1,
            b: 2,
            c: 3,
            d: 4,
            e: 5,
            f: 6,
          },
        },
        "dataset-ds-a",
      ),
    );

    expect(tip).not.toBeNull();
    const html = tip?.html ?? "";
    expect(html).not.toContain("geometry");
    expect(html).not.toContain("__geometry_json");
    expect(html).not.toContain("empty");
    // slice(0, 5) — at most five property rows are rendered.
    expect((html.match(/<b>/g) ?? []).length).toBe(5);
  });

  it("truncates long values to 37 chars plus an ellipsis", () => {
    const deck = renderMap();
    const longValue = "x".repeat(50);

    const tip = deck.getTooltip?.(
      pick({ id: "x", properties: { id: "x", note: longValue } }, "dataset-ds-a"),
    );

    expect(tip?.html).toContain("x".repeat(37) + "…");
    expect(tip?.html).not.toContain("x".repeat(38));
  });

  it("renders html in property keys and values as text, not markup", () => {
    const deck = renderMap();
    const keyPayload = '<img src=x onerror="alert(1)">';
    const valuePayload = "<svg onload=alert(2)>";

    const tip = deck.getTooltip?.(
      pick(
        { id: "x", properties: { id: "x", [keyPayload]: "k", evil: valuePayload } },
        "dataset-ds-a",
      ),
    );

    // deck.gl assigns `html` to innerHTML — do the same and inspect the DOM.
    const el = document.createElement("div");
    el.innerHTML = tip?.html ?? "";
    expect(el.querySelector("img, svg, script")).toBeNull();
    const tags = Array.from(el.querySelectorAll("*"), (n) => n.tagName);
    expect(new Set(tags)).toEqual(new Set(["DIV", "B", "BR"]));
    const attrs = Array.from(el.querySelectorAll("*")).flatMap((n) =>
      n.getAttributeNames(),
    );
    expect(attrs).toEqual(["style"]);
    expect(el.textContent).toContain(keyPayload);
    expect(el.textContent).toContain(valuePayload);
  });

  it("escapes after truncating, so no entity is split", () => {
    const deck = renderMap();

    const tip = deck.getTooltip?.(
      pick({ id: "x", properties: { id: "x", note: "x".repeat(36) + "<<<<<<" } }, "dataset-ds-a"),
    );

    expect(tip?.html).toContain("x".repeat(36) + "&lt;…");
  });

  it("is suppressed while a drawing tool is active", () => {
    useAnnotationsStore.setState({ activeDrawMode: "marker" });
    const deck = renderMap();

    expect(
      deck.getTooltip?.(
        pick({ id: "x", properties: { id: "x", name: "Penrose" } }, "dataset-ds-a"),
      ),
    ).toBeNull();
  });
});
