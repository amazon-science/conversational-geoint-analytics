import { describe, it, expect } from "vitest";
import {
    isSpatial,
    isTemporal,
    isQueryable,
    isManaged,
    isStreaming,
    isProcessable,
    byteSize,
    rowCount,
    deriveCapabilities,
    getColumns,
    getIdentityColumn,
    DataStructure,
    FillPattern,
    TableFormat,
    ObjectStatus,
    type WorkspaceRef,
    type WorkspaceObject,
} from "../../src/types/workspace-object.js";

/**
 * Contract: workspace-object.ts exports six capability predicates.
 *
 * Each predicate DERIVES its answer from the object's source fields —
 * the same derivation xylem's _to_response() uses server-side:
 *
 *   isSpatial      → dimensions.spatial != null
 *   isTemporal     → dimensions.temporal != null
 *   isQueryable    → structure === "structured"
 *   isProcessable  → structure === "blob"
 *   isManaged      → table_format === "iceberg"
 *   isStreaming    → fill_pattern === "streaming"
 *
 * There are NO wire capability booleans — the API ships only source
 * fields. Each predicate must return false (never undefined/null) when
 * its source field is null/absent.
 *
 * deriveCapabilities(obj) bundles all six for callers that want the
 * flags object shape.
 *
 * rowCount / byteSize read the ONE overloaded `size` field (WorkspaceRef.size:
 * "Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED)"). They key on
 * sizeIsBytes — the two structures that carry bytes — rather than on
 * !isQueryable, because a tool payload may omit `structure` entirely and the
 * server reads an absent one as STRUCTURED.
 */

function makeRef(overrides: Partial<WorkspaceRef> = {}): WorkspaceRef {
    return {
        id: "obj-1",
        title: "Test object",
        structure: null,
        mime_type: null,
        table_format: null,
        dimensions: null,
        annotations: null,
        parent_dataset_ids: [],
        ...overrides,
    };
}

const spatialDims = { spatial: { geometry_column: "geom" } };
const temporalDims = { temporal: { timestamp_column: "ts" } };
describe("dimension-derived predicates", () => {
    it("isSpatial derives from dimensions.spatial", () => {
        expect(isSpatial(makeRef({ dimensions: spatialDims as never }))).toBe(true);
        expect(isSpatial(makeRef({ dimensions: temporalDims as never }))).toBe(false);
        expect(isSpatial(makeRef({ dimensions: null }))).toBe(false);
    });

    it("isTemporal derives from dimensions.temporal", () => {
        expect(isTemporal(makeRef({ dimensions: temporalDims as never }))).toBe(true);
        expect(isTemporal(makeRef({ dimensions: spatialDims as never }))).toBe(false);
    });

    it("a dimensions object without the axis is not that capability", () => {
        const ref = makeRef({ dimensions: temporalDims as never });
        expect(isSpatial(ref)).toBe(false);
    });
});

describe("structure-derived predicates", () => {
    it("isQueryable is structure === structured", () => {
        expect(isQueryable(makeRef({ structure: DataStructure.STRUCTURED }))).toBe(true);
        expect(isQueryable(makeRef({ structure: DataStructure.UNSTRUCTURED }))).toBe(false);
        expect(isQueryable(makeRef({ structure: DataStructure.BLOB }))).toBe(false);
    });

    it("isProcessable is structure === blob", () => {
        expect(isProcessable(makeRef({ structure: DataStructure.BLOB }))).toBe(true);
        expect(isProcessable(makeRef({ structure: DataStructure.STRUCTURED }))).toBe(false);
    });

    it("null structure is neither queryable nor processable", () => {
        const ref = makeRef({ structure: null });
        expect(isQueryable(ref)).toBe(false);
        expect(isProcessable(ref)).toBe(false);
    });
});

describe("storage/lifecycle-derived predicates", () => {
    it("isManaged is table_format === iceberg", () => {
        expect(isManaged(makeRef({ table_format: TableFormat.ICEBERG }))).toBe(true);
        expect(isManaged(makeRef({ table_format: TableFormat.PARQUET }))).toBe(false);
        expect(isManaged(makeRef({ table_format: null }))).toBe(false);
    });

    it("isStreaming derives from fill_pattern", () => {
        const obj = {
            ...makeRef(),
            fill_pattern: FillPattern.STREAMING,
        } as unknown as WorkspaceObject;
        expect(isStreaming(obj)).toBe(true);

        const snap = {
            ...makeRef(),
            fill_pattern: FillPattern.SNAPSHOT,
        } as unknown as WorkspaceObject;
        expect(isStreaming(snap)).toBe(false);
        // A ref without fill_pattern is not streaming.
        expect(isStreaming(makeRef())).toBe(false);
    });
});

describe("defaults", () => {
    it("every predicate returns false on a bare ref", () => {
        const ref = makeRef();
        for (const fn of [isSpatial, isTemporal, isQueryable, isManaged, isStreaming, isProcessable]) {
            expect(fn(ref)).toBe(false);
        }
    });
});

describe("deriveCapabilities", () => {
    it("bundles all six predicates from source fields", () => {
        const obj = {
            ...makeRef({
                structure: DataStructure.STRUCTURED,
                table_format: TableFormat.ICEBERG,
                dimensions: { ...spatialDims, ...temporalDims } as never,
            }),
            fill_pattern: FillPattern.STREAMING,
        } as unknown as WorkspaceObject;

        expect(deriveCapabilities(obj)).toEqual({
            is_spatial: true,
            is_temporal: true,
            is_queryable: true,
            is_managed: true,
            is_streaming: true,
            is_processable: false,
        });
    });
});

describe("enum re-exports", () => {
    it("re-exports DataStructure, FillPattern and TableFormat value maps", () => {
        expect(DataStructure.STRUCTURED).toBe("structured");
        expect(DataStructure.BLOB).toBe("blob");
        expect(FillPattern.STREAMING).toBe("streaming");
        expect(TableFormat.ICEBERG).toBe("iceberg");
    });

    it("aliases DatasetStatus as ObjectStatus with the full lifecycle", () => {
        expect(ObjectStatus.PENDING).toBe("pending");
        expect(ObjectStatus.COMPLETE).toBe("complete");
    });
});

describe("size readings", () => {
    it("reads size as rows for a structured object", () => {
        const obj = makeRef({ structure: DataStructure.STRUCTURED, size: 1234 } as never);
        expect(rowCount(obj)).toBe(1234);
        expect(byteSize(obj)).toBe(0);
    });

    it("prefers current_count over size when both are set", () => {
        const obj = {
            ...makeRef({ structure: DataStructure.STRUCTURED } as never),
            size: 10,
            current_count: 42,
        } as unknown as WorkspaceObject;
        expect(rowCount(obj)).toBe(42);
    });

    it("reads size as bytes for blob and unstructured content", () => {
        for (const structure of [DataStructure.BLOB, DataStructure.UNSTRUCTURED]) {
            const obj = makeRef({ structure, size: 4096 } as never);
            expect(byteSize(obj)).toBe(4096);
            expect(rowCount(obj)).toBe(0);
        }
    });

    it("reads size as rows when the structure is absent", () => {
        const obj = { id: "cedar-1", title: "Ships", size: 10 } as never;
        expect(rowCount(obj)).toBe(10);
        expect(byteSize(obj)).toBe(0);
    });

    it("claims bytes only for the two structures that carry them", () => {
        const unknown = makeRef({ structure: "quantum" as never, size: 900 } as never);
        expect(byteSize(unknown)).toBe(0);
        expect(rowCount(unknown)).toBe(900);
    });

    it("reads a blob with no recorded size as zero bytes", () => {
        const obj = makeRef({ structure: DataStructure.BLOB, size: null } as never);
        expect(byteSize(obj)).toBe(0);
        expect(rowCount(obj)).toBe(0);
    });

    it("falls back to size when current_count is zero", () => {
        const obj = {
            ...makeRef({ structure: DataStructure.STRUCTURED } as never),
            size: 17,
            current_count: 0,
        } as unknown as WorkspaceObject;
        expect(rowCount(obj)).toBe(17);
    });

    it("reports 0 for both readings when size is absent", () => {
        const obj = makeRef({ structure: DataStructure.STRUCTURED } as never);
        expect(rowCount(obj)).toBe(0);
        expect(byteSize(obj)).toBe(0);
    });
});

describe("tabular accessors", () => {
    const tabularDims = {
        tabular: {
            columns: [
                { name: "OBJECTID", type: "int64" },
                { name: "name", type: "string" },
            ],
            identity_column: "OBJECTID",
        },
    };

    it("getColumns reads dimensions.tabular.columns", () => {
        const ref = makeRef({ dimensions: tabularDims as never });
        expect(getColumns(ref)).toEqual([
            { name: "OBJECTID", type: "int64" },
            { name: "name", type: "string" },
        ]);
    });

    it("getColumns is null for unknown schema", () => {
        expect(getColumns(makeRef({ dimensions: null }))).toBeNull();
        expect(getColumns(makeRef({ dimensions: {} as never }))).toBeNull();
        expect(
            getColumns(makeRef({ dimensions: { tabular: {} } as never })),
        ).toBeNull();
    });

    it("getIdentityColumn reads the declared identity", () => {
        const ref = makeRef({ dimensions: tabularDims as never });
        expect(getIdentityColumn(ref)).toBe("OBJECTID");
    });

    it("getIdentityColumn is null when undeclared", () => {
        expect(getIdentityColumn(makeRef({ dimensions: null }))).toBeNull();
        expect(
            getIdentityColumn(
                makeRef({
                    dimensions: { tabular: { columns: [] } } as never,
                }),
            ),
        ).toBeNull();
    });
});
