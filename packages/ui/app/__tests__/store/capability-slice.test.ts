import {
    useCapabilityStore,
    spatialObjectIds,
    temporalObjectIds,
    queryableObjectIds,
    objectDimensions,
    objectSpatialExtent,
    objectTemporalRange,
    objectTimestampColumn,
    objectGeometryColumn,
    objectAnnotations,
    annotationFacets,
    objectsByAnnotation,
} from "@/lib/store/capability-slice";
import type { WorkspaceObject } from "@fangorn/core";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

function makeObj(overrides: Partial<WorkspaceObject> & { id: string }): WorkspaceObject {
    return {
        workspace_id: "ws-1",
        source: "test",
        type: "SPATIAL",
        data_expired: false,
        status: "complete",
        progress: 1,
        current_count: 100,
        parent_dataset_ids: [],
        ...overrides,
    } as WorkspaceObject;
}

const spatialTemporal = makeObj({
    id: "obj-spatial-temporal",
    capabilities: {
        is_spatial: true,
        is_temporal: true,
        is_queryable: true,
        is_managed: false,
        is_streaming: false,
        is_processable: false,
    },
    structure: "structured",
    dimensions: {
        tabular: {
            columns: [
                { name: "geometry", type: "geometry" },
                { name: "timestamp", type: "datetime64[ns]" },
            ],
        },
        spatial: {
            crs: "EPSG:4326",
            extent: [-122.5, 37.7, -122.3, 37.9],
            geometry_column: "geometry",
        },
        temporal: {
            timezone: "UTC",
            time_range: ["2026-01-01T00:00:00Z", "2026-06-30T00:00:00Z"],
            timestamp_column: "timestamp",
        },
    },
    annotations: [
        { key: "entity:vessel", value: "12" },
        { key: "topic", value: "maritime_security" },
    ],
});

const tabularOnly = makeObj({
    id: "obj-tabular",
    capabilities: {
        is_spatial: false,
        is_temporal: false,
        is_queryable: true,
        is_managed: false,
        is_streaming: false,
        is_processable: false,
    },
    structure: "structured",
    dimensions: { tabular: { columns: [{ name: "id", type: "string" }] } },
    annotations: [
        { key: "entity:person", value: "3" },
        { key: "topic", value: "maritime_security" },
    ],
});

const noCaps = makeObj({
    id: "obj-no-caps",
    capabilities: undefined,
    dimensions: undefined,
    annotations: undefined,
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

beforeEach(() => {
    useCapabilityStore.setState({ capabilities: {} });
});

describe("useCapabilityStore", () => {
    describe("syncFromObjects", () => {
        it("populates capabilities from workspace objects", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly]);

            const state = useCapabilityStore.getState();
            expect(Object.keys(state.capabilities)).toHaveLength(2);
            expect(state.capabilities["obj-spatial-temporal"].isSpatial).toBe(true);
            expect(state.capabilities["obj-spatial-temporal"].isTemporal).toBe(true);
            expect(state.capabilities["obj-tabular"].isSpatial).toBe(false);
            expect(state.capabilities["obj-tabular"].isQueryable).toBe(true);
        });

        it("extracts structure, dimensions, and annotations", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);

            const caps = useCapabilityStore.getState().capabilities["obj-spatial-temporal"];
            expect(caps.structure).toBe("structured");
            expect(caps.dimensions?.tabular?.columns).toHaveLength(2);
            expect(caps.dimensions?.spatial?.crs).toBe("EPSG:4326");
            expect(caps.annotations).toHaveLength(2);
        });

        it("handles objects with null capabilities/dimensions/annotations", () => {
            useCapabilityStore.getState().syncFromObjects([noCaps]);

            const caps = useCapabilityStore.getState().capabilities["obj-no-caps"];
            expect(caps.isSpatial).toBe(false);
            expect(caps.isTemporal).toBe(false);
            expect(caps.dimensions).toBeNull();
            expect(caps.annotations).toBeNull();
        });

        it("is idempotent on repeated call with same data", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);
            const first = useCapabilityStore.getState().capabilities;

            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);
            const second = useCapabilityStore.getState().capabilities;

            // Same reference — no state update triggered
            expect(first).toBe(second);
        });

        it("keeps entries for objects absent from the synced slice", () => {
            // Upsert, not replace. Callers pass whatever slice they hold — one
            // page of the list, a search result, a by-id resolve — never the
            // whole workspace. Rebuilding the map from the argument silently
            // evicted the capabilities that drive viewport routing for every
            // object that happened not to be in that slice.
            useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly]);
            expect(Object.keys(useCapabilityStore.getState().capabilities)).toHaveLength(2);

            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);

            const caps = useCapabilityStore.getState().capabilities;
            expect(Object.keys(caps).sort()).toEqual([
                "obj-spatial-temporal",
                "obj-tabular",
            ]);
            expect(caps["obj-tabular"]).toBeDefined();
        });

        it("merges a disjoint slice instead of replacing the map", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);
            useCapabilityStore.getState().syncFromObjects([tabularOnly]);

            const caps = useCapabilityStore.getState().capabilities;
            expect(Object.keys(caps).sort()).toEqual([
                "obj-spatial-temporal",
                "obj-tabular",
            ]);
        });

        it("preserves entry identity for objects it did not change", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);
            const untouched =
                useCapabilityStore.getState().capabilities["obj-spatial-temporal"];

            useCapabilityStore.getState().syncFromObjects([tabularOnly]);

            expect(
                useCapabilityStore.getState().capabilities["obj-spatial-temporal"],
            ).toBe(untouched);
        });
    });

    describe("removeObject", () => {
        it("removes a single entry", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly]);
            useCapabilityStore.getState().removeObject("obj-tabular");

            const state = useCapabilityStore.getState();
            expect(state.capabilities["obj-tabular"]).toBeUndefined();
            expect(state.capabilities["obj-spatial-temporal"]).toBeDefined();
        });

        it("is no-op for unknown ID", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal]);
            const before = useCapabilityStore.getState();

            useCapabilityStore.getState().removeObject("unknown");
            const after = useCapabilityStore.getState();

            expect(before).toBe(after);
        });
    });

    describe("reset", () => {
        it("clears all capabilities", () => {
            useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly]);
            useCapabilityStore.getState().reset();

            expect(useCapabilityStore.getState().capabilities).toEqual({});
        });
    });
});

describe("capability selectors", () => {
    beforeEach(() => {
        useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly, noCaps]);
    });

    it("spatialObjectIds returns only spatial IDs", () => {
        const ids = spatialObjectIds(useCapabilityStore.getState());
        expect(ids).toEqual(["obj-spatial-temporal"]);
    });

    it("temporalObjectIds returns only temporal IDs", () => {
        const ids = temporalObjectIds(useCapabilityStore.getState());
        expect(ids).toEqual(["obj-spatial-temporal"]);
    });

    it("queryableObjectIds returns only queryable IDs", () => {
        const ids = queryableObjectIds(useCapabilityStore.getState());
        expect(ids).toEqual(expect.arrayContaining(["obj-spatial-temporal", "obj-tabular"]));
        expect(ids).toHaveLength(2);
    });
});

describe("dimensional accessors", () => {
    beforeEach(() => {
        useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly]);
    });

    it("objectDimensions returns Dimensions for known ID", () => {
        const dims = objectDimensions(useCapabilityStore.getState(), "obj-spatial-temporal");
        expect(dims?.spatial?.crs).toBe("EPSG:4326");
        expect(dims?.temporal?.timezone).toBe("UTC");
    });

    it("objectDimensions returns null for unknown ID", () => {
        expect(objectDimensions(useCapabilityStore.getState(), "unknown")).toBeNull();
    });

    it("objectSpatialExtent returns extent array", () => {
        const extent = objectSpatialExtent(useCapabilityStore.getState(), "obj-spatial-temporal");
        expect(extent).toEqual([-122.5, 37.7, -122.3, 37.9]);
    });

    it("objectSpatialExtent returns null when no spatial dimension", () => {
        expect(objectSpatialExtent(useCapabilityStore.getState(), "obj-tabular")).toBeNull();
    });

    it("objectTemporalRange returns time_range", () => {
        const range = objectTemporalRange(useCapabilityStore.getState(), "obj-spatial-temporal");
        expect(range).toEqual(["2026-01-01T00:00:00Z", "2026-06-30T00:00:00Z"]);
    });

    it("objectTimestampColumn returns timestamp_column name", () => {
        expect(objectTimestampColumn(useCapabilityStore.getState(), "obj-spatial-temporal")).toBe("timestamp");
    });

    it("objectGeometryColumn returns geometry_column name", () => {
        expect(objectGeometryColumn(useCapabilityStore.getState(), "obj-spatial-temporal")).toBe("geometry");
    });

    it("returns null when dimension is missing", () => {
        expect(objectTemporalRange(useCapabilityStore.getState(), "obj-tabular")).toBeNull();
        expect(objectGeometryColumn(useCapabilityStore.getState(), "obj-tabular")).toBeNull();
    });
});

describe("annotation accessors", () => {
    beforeEach(() => {
        useCapabilityStore.getState().syncFromObjects([spatialTemporal, tabularOnly, noCaps]);
    });

    it("objectAnnotations returns annotation list for known ID", () => {
        const anns = objectAnnotations(useCapabilityStore.getState(), "obj-spatial-temporal");
        expect(anns).toHaveLength(2);
        expect(anns![0].key).toBe("entity:vessel");
    });

    it("objectAnnotations returns null for object with no annotations", () => {
        expect(objectAnnotations(useCapabilityStore.getState(), "obj-no-caps")).toBeNull();
    });

    it("annotationFacets groups by namespace", () => {
        const facets = annotationFacets(useCapabilityStore.getState());

        // "entity" namespace contains "entity:vessel" and "entity:person"
        expect(facets["entity"]).toBeDefined();
        expect(facets["entity"]["entity:vessel"]).toEqual(["obj-spatial-temporal"]);
        expect(facets["entity"]["entity:person"]).toEqual(["obj-tabular"]);

        // "topic" namespace contains "topic" key from both objects
        expect(facets["topic"]).toBeDefined();
        expect(facets["topic"]["topic"]).toEqual(
            expect.arrayContaining(["obj-spatial-temporal", "obj-tabular"]),
        );
    });

    it("annotationFacets handles objects with no annotations", () => {
        // noCaps has no annotations — should not appear in any facet
        const facets = annotationFacets(useCapabilityStore.getState());
        for (const namespace of Object.values(facets)) {
            for (const ids of Object.values(namespace)) {
                expect(ids).not.toContain("obj-no-caps");
            }
        }
    });

    it("objectsByAnnotation filters by exact key", () => {
        const ids = objectsByAnnotation(useCapabilityStore.getState(), "entity:vessel");
        expect(ids).toEqual(["obj-spatial-temporal"]);
    });

    it("objectsByAnnotation filters by key + value", () => {
        const ids = objectsByAnnotation(useCapabilityStore.getState(), "topic", "maritime_security");
        expect(ids).toEqual(expect.arrayContaining(["obj-spatial-temporal", "obj-tabular"]));
    });

    it("objectsByAnnotation returns empty for non-matching value", () => {
        const ids = objectsByAnnotation(useCapabilityStore.getState(), "topic", "nonexistent");
        expect(ids).toEqual([]);
    });
});
