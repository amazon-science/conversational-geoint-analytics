/**
 * Single routing authority for "what loads into what viewports".
 *
 * Maps a workspace object to the viewport targets it can open in, derived
 * from the object model's three axes — kept deliberately separate:
 *
 *   semantics (dimensions)  → map / timeline
 *   structure (structure)   → data-table / artifacts
 *   storage   (table_format, fill_pattern) → NEVER routes; badges only
 *
 * All predicates come from @fangorn/core, which derives from the source
 * fields (dimensions/structure/...) rather than trusting the denormalized
 * wire `capabilities` booleans. Explorer list badges, detail-view actions,
 * and the plugin registry should all answer "where can this open?" through
 * this function, not by reading `obj.capabilities.*` directly.
 */

import {
  isQueryable,
  isSpatial,
  isTemporal,
  type ViewportType,
  type WorkspaceObject,
} from '@fangorn/core';

export interface ViewportTarget {
  viewport: ViewportType;
  /** Viewport state payload that opens this object in that viewport. */
  state: Record<string, unknown>;
}

export function viewportsForObject(obj: WorkspaceObject): ViewportTarget[] {
  const targets: ViewportTarget[] = [];

  // Semantics axis — what the data IS.
  if (isSpatial(obj)) {
    targets.push({ viewport: 'map', state: { objectId: obj.id } });
  }
  if (isTemporal(obj)) {
    targets.push({ viewport: 'timeline', state: { objectId: obj.id } });
  }
  // Structure axis — how the data is shaped.
  if (isQueryable(obj)) {
    targets.push({ viewport: 'data-table', state: { objectId: obj.id } });
  }
  if (obj.structure === 'unstructured' || obj.structure === 'blob') {
    targets.push({ viewport: 'artifacts', state: { objectId: obj.id } });
  }

  return targets;
}
