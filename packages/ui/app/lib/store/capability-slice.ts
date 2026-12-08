import { create } from "zustand";
import type {
    WorkspaceObject,
    Dimensions,
    Annotation,
    ObjectCapabilities,
} from "@fangorn/core";
import { deriveCapabilities } from "@fangorn/core";

export type { ObjectCapabilities } from "@fangorn/core";

export interface CapabilityState {
    capabilities: Record<string, ObjectCapabilities>;

    /**
     * Merge capabilities for the given objects into the cache.
     *
     * Upsert, not replace: callers supply whatever slice they happen to hold
     * (a list page, a search result, a by-id resolve), never the whole
     * workspace. Entries for objects absent from `objects` are left alone —
     * removal is explicit (`removeObject`) or wholesale (`reset`).
     *
     * State is unchanged when no flags changed, so a poll that finds nothing
     * new does not re-render subscribers.
     */
    syncFromObjects: (objects: WorkspaceObject[]) => void;

    /** Remove a single object from the cache. */
    removeObject: (id: string) => void;

    /** Clear all capabilities (workspace switch). */
    reset: () => void;
}

function extractCapabilities(obj: WorkspaceObject): ObjectCapabilities {
    // Derive from source fields (dimensions/structure/table_format/
    // fill_pattern) — the wire `capabilities` booleans are only a fallback
    // for thin payloads. See @fangorn/core capability predicates.
    const caps = deriveCapabilities(obj);
    return {
        isSpatial: caps.is_spatial,
        isTemporal: caps.is_temporal,
        isQueryable: caps.is_queryable,
        isManaged: caps.is_managed,
        isStreaming: caps.is_streaming,
        isProcessable: caps.is_processable,
        structure: obj.structure ?? null,
        dimensions: obj.dimensions ?? null,
        annotations: obj.annotations ?? null,
    };
}

/** Recursive value equality for plain JSON-serializable data (no cycles, no functions). */
function deepEqual(a: unknown, b: unknown): boolean {
    if (a === b) return true;
    if (a == null || b == null) return a === b;
    if (typeof a !== typeof b) return false;
    if (Array.isArray(a)) {
        if (!Array.isArray(b) || a.length !== b.length) return false;
        return a.every((v, i) => deepEqual(v, b[i]));
    }
    if (typeof a === "object") {
        const ka = Object.keys(a as Record<string, unknown>);
        const kb = Object.keys(b as Record<string, unknown>);
        if (ka.length !== kb.length) return false;
        return ka.every((k) =>
            deepEqual((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]),
        );
    }
    return false;
}

/** Compare capability fields — skip state update if unchanged. */
function capsEqual(a: ObjectCapabilities, b: ObjectCapabilities): boolean {
    return (
        a.isSpatial === b.isSpatial &&
        a.isTemporal === b.isTemporal &&
        a.isQueryable === b.isQueryable &&
        a.isManaged === b.isManaged &&
        a.isStreaming === b.isStreaming &&
        a.isProcessable === b.isProcessable &&
        a.structure === b.structure &&
        deepEqual(a.dimensions, b.dimensions) &&
        deepEqual(a.annotations, b.annotations)
    );
}

export const useCapabilityStore = create<CapabilityState>((set) => ({
    capabilities: {},

    syncFromObjects: (objects) =>
        set((state) => {
            let next: Record<string, ObjectCapabilities> | null = null;

            for (const obj of objects) {
                const id = obj.id;
                const caps = extractCapabilities(obj);
                const prev = state.capabilities[id];
                if (prev && capsEqual(prev, caps)) continue;
                // Copy-on-first-write so an unchanged sync returns the same
                // object identity and subscribers don't re-render.
                next ??= { ...state.capabilities };
                next[id] = caps;
            }

            return next ? { capabilities: next } : state;
        }),

    removeObject: (id) =>
        set((state) => {
            if (!(id in state.capabilities)) return state;
            const { [id]: _, ...rest } = state.capabilities;
            return { capabilities: rest };
        }),

    reset: () => set({ capabilities: {} }),
}));

// Capability selectors — filter object IDs by boolean flag

export function spatialObjectIds(state: CapabilityState): string[] {
    return Object.entries(state.capabilities)
        .filter(([, c]) => c.isSpatial)
        .map(([id]) => id);
}

export function temporalObjectIds(state: CapabilityState): string[] {
    return Object.entries(state.capabilities)
        .filter(([, c]) => c.isTemporal)
        .map(([id]) => id);
}

export function queryableObjectIds(state: CapabilityState): string[] {
    return Object.entries(state.capabilities)
        .filter(([, c]) => c.isQueryable)
        .map(([id]) => id);
}

// Dimensional accessors — per-object

export function objectDimensions(state: CapabilityState, id: string): Dimensions | null {
    return state.capabilities[id]?.dimensions ?? null;
}

export function objectSpatialExtent(state: CapabilityState, id: string): number[] | null {
    return state.capabilities[id]?.dimensions?.spatial?.extent ?? null;
}

export function objectTemporalRange(state: CapabilityState, id: string): string[] | null {
    return state.capabilities[id]?.dimensions?.temporal?.time_range ?? null;
}

export function objectTimestampColumn(state: CapabilityState, id: string): string | null {
    return state.capabilities[id]?.dimensions?.temporal?.timestamp_column ?? null;
}

export function objectGeometryColumn(state: CapabilityState, id: string): string | null {
    return state.capabilities[id]?.dimensions?.spatial?.geometry_column ?? null;
}

// Annotation accessors — namespace-aware

export function objectAnnotations(state: CapabilityState, id: string): Annotation[] | null {
    return state.capabilities[id]?.annotations ?? null;
}

/**
 * Build a namespace-grouped annotation index.
 *
 * Keys use `namespace:subset` convention (e.g. `entity:vessel` → namespace `entity`).
 * Keys without `:` use the whole key as the namespace.
 *
 * Returns: `{ namespace: { key: [objectId, ...] } }`
 */
export function annotationFacets(
    state: CapabilityState,
): Record<string, Record<string, string[]>> {
    const facets: Record<string, Record<string, string[]>> = {};

    for (const [id, caps] of Object.entries(state.capabilities)) {
        if (!caps.annotations) continue;
        for (const ann of caps.annotations) {
            const colonIdx = ann.key.indexOf(":");
            const namespace = colonIdx > 0 ? ann.key.slice(0, colonIdx) : ann.key;

            if (!facets[namespace]) facets[namespace] = {};
            if (!facets[namespace][ann.key]) facets[namespace][ann.key] = [];
            facets[namespace][ann.key].push(id);
        }
    }

    return facets;
}

export function objectsByAnnotation(
    state: CapabilityState,
    key: string,
    value?: string,
): string[] {
    const result: string[] = [];

    for (const [id, caps] of Object.entries(state.capabilities)) {
        if (!caps.annotations) continue;
        const match = caps.annotations.some(
            (ann) => ann.key === key && (value === undefined || ann.value === value),
        );
        if (match) result.push(id);
    }

    return result;
}
