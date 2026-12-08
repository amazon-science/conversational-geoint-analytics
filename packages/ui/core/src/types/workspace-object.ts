/**
 * WorkspaceObject types — generated from Pydantic models via OpenAPI.
 *
 * Types are sourced from `generated/xylem.d.ts` (produced by `make
 * codegen-types`) and re-exported with clean SDK names. WorkspaceRef is the
 * generated projection of heartwood's model (anchored via xylem's
 * /contracts/workspace-ref route); the openapi-codegen-check pre-commit hook
 * enforces heartwood ↔ UI consistency. Capability predicates are the only
 * hand-written logic — they derive from source fields, mirroring heartwood's
 * computed properties.
 */

import type { components } from "./generated/xylem";

// ---------------------------------------------------------------------------
// Enums (re-exported from generated const value maps)
// ---------------------------------------------------------------------------

import { DataStructure, FillPattern, TableFormat } from "./enums";

export { DataStructure, FillPattern, TableFormat } from "./enums";
export { DatasetStatus as ObjectStatus } from "./enums";

// ---------------------------------------------------------------------------
// Supporting types
// ---------------------------------------------------------------------------

/** Tabular structural capability — column schema and row identity. */
export type TabularInfo = components["schemas"]["TabularInfo"];

/**
 * Tabular shape as it arrives in untrusted tool-result JSON.
 *
 * {@link TabularInfo} is whole-or-absent — columns and identity are both
 * required — because it comes off the validated API. Tool results are
 * hand-parsed from an agent payload that no schema has vetted, so a
 * renderer must treat every field as possibly missing or null. Derived
 * from `TabularInfo` so the two cannot drift, and shared so the renderers
 * that parse those payloads cannot drift from each other.
 */
export type LooseTabularInfo = {
    [K in keyof TabularInfo]?: TabularInfo[K] | null;
};

/** Spatial dimensional capability — CRS, bounding box, column bindings. */
export type SpatialInfo = components["schemas"]["SpatialInfo"];

/** Temporal dimensional capability — timezone, time range, column bindings. */
export type TemporalInfo = components["schemas"]["TemporalInfo"];

/** Container for closed-set dimensional capabilities. */
export type Dimensions = components["schemas"]["Dimensions"];

/** Object-level metadata for filtering and faceting. */
export type Annotation = components["schemas"]["Annotation"];

/** Object provenance — creation context and lineage. */
export type ObjectProvenance = components["schemas"]["ProvenanceResponse"];

/** Column schema entry. */
export interface ColumnInfo {
    name: string;
    type: string;
}

// ---------------------------------------------------------------------------
// Core types
// ---------------------------------------------------------------------------

/**
 * Full workspace object as returned by the Xylem REST API.
 *
 * This is the canonical type for all data tracked in a workspace.
 */
export type WorkspaceObject = components["schemas"]["WorkspaceObjectResponse"];

/**
 * Consumer projection of a workspace object — no S3 location or
 * operational fields. Generated from heartwood's WorkspaceRef model
 * (the reciprocal contract): what entmoot's gateway emits as tool
 * artifacts is exactly this shape.
 */
export type WorkspaceRef = components["schemas"]["WorkspaceRef"];

// ---------------------------------------------------------------------------
// ObjectCapabilities — denormalized capability cache entry
// ---------------------------------------------------------------------------

export interface ObjectCapabilities {
    isSpatial: boolean;
    isTemporal: boolean;
    isQueryable: boolean;
    isManaged: boolean;
    isStreaming: boolean;
    isProcessable: boolean;
    structure: DataStructure | null;
    dimensions: Dimensions | null;
    annotations: Annotation[] | null;
}

// ---------------------------------------------------------------------------
// Capability utilities
// ---------------------------------------------------------------------------
//
// Each predicate DERIVES its answer from the object's source fields —
// mirroring heartwood's computed properties on WorkspaceObject/WorkspaceRef.
// The three axes are deliberately kept apart:
//
//   semantics  (dimensions)    → isSpatial / isTemporal
//   structure  (structure)     → isQueryable / isProcessable
//   storage    (table_format,
//               fill_pattern)  → isManaged / isStreaming
//
// There are NO wire capability booleans — the API ships only the source
// fields, and the openapi-codegen-check hook keeps this file's input types
// in lockstep with heartwood.

/** WorkspaceObject carries fill_pattern; WorkspaceRef does not. */
type MaybeFilled = { fill_pattern?: FillPattern | null };

/**
 * The `structure` field alone. The structure-axis predicates read nothing else,
 * so they also accept the partial object shapes tool results carry.
 */
export interface HasStructure {
    structure?: DataStructure | string | null;
}

/** Column schema from the tabular dimension, or null when unknown. */
export function getColumns(
    obj: WorkspaceObject | WorkspaceRef,
): ColumnInfo[] | null {
    return (obj.dimensions?.tabular?.columns as ColumnInfo[] | undefined) ?? null;
}

/** Declared per-row identity column, or null. */
export function getIdentityColumn(
    obj: WorkspaceObject | WorkspaceRef,
): string | null {
    return obj.dimensions?.tabular?.identity_column ?? null;
}

/** Has spatial dimensional capability (dimensions.spatial). */
export function isSpatial(obj: WorkspaceObject | WorkspaceRef): boolean {
    return obj.dimensions?.spatial != null;
}

/** Has temporal dimensional capability (dimensions.temporal). */
export function isTemporal(obj: WorkspaceObject | WorkspaceRef): boolean {
    return obj.dimensions?.temporal != null;
}

/** Has tabular dimensional capability (dimensions.tabular). */
export function isTabular(obj: WorkspaceObject | WorkspaceRef): boolean {
    return obj.dimensions?.tabular != null;
}

/** Can be queried via DuckDB SQL (structure === STRUCTURED). */
export function isQueryable(obj: HasStructure): boolean {
    return obj.structure === DataStructure.STRUCTURED;
}

/** Binary content needing a processor (structure === BLOB). */
export function isProcessable(obj: HasStructure): boolean {
    return obj.structure === DataStructure.BLOB;
}

/** Has Iceberg catalog management (table_format === ICEBERG). */
export function isManaged(obj: WorkspaceObject | WorkspaceRef): boolean {
    return obj.table_format === TableFormat.ICEBERG;
}

/** Continuously receiving data (fill_pattern === STREAMING). */
export function isStreaming(obj: WorkspaceObject | WorkspaceRef): boolean {
    return (obj as MaybeFilled).fill_pattern === FillPattern.STREAMING;
}

/**
 * The fields the size helpers read. `size` is ONE overloaded field: a row count
 * for a structured object, a byte count for anything else (see WorkspaceRef.size).
 */
export interface HasSize extends HasStructure {
    size?: number | null;
    current_count?: number | null;
}

/**
 * True when `size` is a byte count rather than a row count.
 *
 * Keyed on the two structures that carry bytes, NOT on `!isQueryable`: a tool
 * payload may omit `structure` entirely, and the server reads an absent one as
 * STRUCTURED — so the inverse of "is queryable" would report a missing structure
 * as bytes and lose the row count it does have.
 */
export function sizeIsBytes(obj: HasStructure): boolean {
    return (
        obj.structure === DataStructure.UNSTRUCTURED ||
        obj.structure === DataStructure.BLOB
    );
}

/**
 * Rows the object holds, 0 when its `size` means bytes. `current_count` is the
 * authoritative count where present; `size` is the fallback.
 */
export function rowCount(obj: HasSize): number {
    if (sizeIsBytes(obj)) return 0;
    return obj.current_count || obj.size || 0;
}

/** Bytes the object occupies, 0 when its `size` means rows. */
export function byteSize(obj: HasSize): number {
    return sizeIsBytes(obj) ? (obj.size ?? 0) : 0;
}

/** Derived capability flags — plain booleans, one per predicate. */
export interface DerivedCapabilities {
    is_spatial: boolean;
    is_temporal: boolean;
    is_queryable: boolean;
    is_managed: boolean;
    is_streaming: boolean;
    is_processable: boolean;
}

/**
 * Bundle all six capability predicates. Prefer the individual predicates
 * in new code; this exists for callers that need the flags object (caches).
 */
export function deriveCapabilities(
    obj: WorkspaceObject | WorkspaceRef,
): DerivedCapabilities {
    return {
        is_spatial: isSpatial(obj),
        is_temporal: isTemporal(obj),
        is_queryable: isQueryable(obj),
        is_managed: isManaged(obj),
        is_streaming: isStreaming(obj),
        is_processable: isProcessable(obj),
    };
}
