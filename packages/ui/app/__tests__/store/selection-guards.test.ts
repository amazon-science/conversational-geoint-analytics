import { useSelectionStore } from "@/lib/store/selection-slice";
import { useCapabilityStore, type ObjectCapabilities } from "@/lib/store/capability-slice";

// NOTE (#492): the addVisibleDataset / setDatasetLayerStyle capability
// guards moved with map presentation to the per-map viewport-store helpers.
// Their guard behavior is covered in viewport-map-state.test.ts.

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function makeCaps(overrides: Partial<ObjectCapabilities> = {}): ObjectCapabilities {
    return {
        isSpatial: false,
        isTemporal: false,
        isQueryable: false,
        isManaged: false,
        isStreaming: false,
        isProcessable: false,
        structure: null,
        dimensions: null,
        annotations: null,
        ...overrides,
    };
}

beforeEach(() => {
    useSelectionStore.setState({
        focus: null,
        selectedFeatureIds: [],
        hoveredFeatureId: null,
        temporalRange: null,
        temporalField: null,
        spatialFilter: null,
        mapView: null,
    });
    useCapabilityStore.setState({ capabilities: {} });
});

// ---------------------------------------------------------------------------
// setTemporalRange guards
// ---------------------------------------------------------------------------

describe("setTemporalRange (view state, no capability gate)", () => {
    it("sets range when focused object is temporal", () => {
        useCapabilityStore.setState({
            capabilities: { "obj-1": makeCaps({ isTemporal: true }) },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
        });

        useSelectionStore.getState().setTemporalRange(["2026-01-01", "2026-06-30"]);
        expect(useSelectionStore.getState().temporalRange).toEqual(["2026-01-01", "2026-06-30"]);
    });

    it("sets range when the focused dataset declares no time column", () => {
        useCapabilityStore.setState({
            capabilities: { "obj-1": makeCaps({ isTemporal: false }) },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
        });

        useSelectionStore.getState().setTemporalRange(["2026-01-01", "2026-06-30"]);
        expect(useSelectionStore.getState().temporalRange).toEqual(["2026-01-01", "2026-06-30"]);
    });

    it("allows clearing range regardless of capabilities", () => {
        useCapabilityStore.setState({
            capabilities: { "obj-1": makeCaps({ isTemporal: false }) },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
            temporalRange: ["2026-01-01", "2026-06-30"],
        });

        useSelectionStore.getState().setTemporalRange(null);
        expect(useSelectionStore.getState().temporalRange).toBeNull();
    });

    it("allows range when no object is focused", () => {
        useSelectionStore.setState({ focus: null });

        useSelectionStore.getState().setTemporalRange(["2026-01-01", "2026-06-30"]);
        expect(useSelectionStore.getState().temporalRange).toEqual(["2026-01-01", "2026-06-30"]);
    });

    it("allows range when focused object has unknown capabilities", () => {
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-unknown" },
        });

        useSelectionStore.getState().setTemporalRange(["2026-01-01", "2026-06-30"]);
        expect(useSelectionStore.getState().temporalRange).toEqual(["2026-01-01", "2026-06-30"]);
    });
});

// ---------------------------------------------------------------------------
// setTemporalField guards
// ---------------------------------------------------------------------------

describe("setTemporalField (view state, no capability gate)", () => {
    it("sets field when it matches the temporal dimension timestamp_column", () => {
        useCapabilityStore.setState({
            capabilities: {
                "obj-1": makeCaps({
                    isTemporal: true,
                    dimensions: { temporal: { timestamp_column: "event_ts", time_range: null } } as never,
                }),
            },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
        });

        useSelectionStore.getState().setTemporalField("event_ts");
        expect(useSelectionStore.getState().temporalField).toBe("event_ts");
    });

    it("accepts a field other than the declared timestamp_column", () => {
        useCapabilityStore.setState({
            capabilities: {
                "obj-1": makeCaps({
                    isTemporal: true,
                    dimensions: { temporal: { timestamp_column: "event_ts", time_range: null } } as never,
                }),
            },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
        });

        useSelectionStore.getState().setTemporalField("picked_field");
        expect(useSelectionStore.getState().temporalField).toBe("picked_field");
    });

    it("accepts a field when the dataset declares no time column", () => {
        useCapabilityStore.setState({
            capabilities: { "obj-1": makeCaps({ isTemporal: false }) },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
        });

        useSelectionStore.getState().setTemporalField("ts");
        expect(useSelectionStore.getState().temporalField).toBe("ts");
    });

    it("allows clearing field regardless of capabilities", () => {
        useCapabilityStore.setState({
            capabilities: { "obj-1": makeCaps({ isTemporal: false }) },
        });
        useSelectionStore.setState({
            focus: { kind: "dataset", datasetId: "obj-1" },
            temporalField: "event_ts",
        });

        useSelectionStore.getState().setTemporalField(null);
        expect(useSelectionStore.getState().temporalField).toBeNull();
    });

    it("allows field when no object is focused", () => {
        useSelectionStore.setState({ focus: null });

        useSelectionStore.getState().setTemporalField("any_field");
        expect(useSelectionStore.getState().temporalField).toBe("any_field");
    });
});
