/**
 * Contract of viewportsForObject (lib/viewports/object-viewports.ts):
 *
 * THE single routing authority for "what loads into what viewports" in the
 * explorer. Given a workspace object, it returns the viewport targets the
 * object can open in, each derived from ONE axis of the object model:
 *
 *   map        ← isSpatial   (semantics: dimensions.spatial)
 *   timeline   ← isTemporal  (semantics: dimensions.temporal)
 *   data-table ← isQueryable (structure === structured)
 *   artifacts  ← unstructured or blob structure
 *
 * Storage/lifecycle facts (table_format, fill_pattern) are surfaced as
 * badges elsewhere but NEVER route to a viewport — being Iceberg-managed
 * or streaming doesn't change where an object opens.
 */
import { viewportsForObject } from '@/lib/viewports/object-viewports';
import type { WorkspaceObject } from '@fangorn/core';

function makeObject(overrides: Partial<WorkspaceObject> = {}): WorkspaceObject {
  return {
    id: 'obj-1',
    workspace_id: 'ws-1',
    source: 'test',
    location: null,
    title: 'Test',
    description: null,
    size: null,
    status: 'complete',
    progress: 1,
    error_message: null,
    structure: null,
    mime_type: null,
    language: null,
    table_format: null,
    dimensions: null,
    table_name: null,
    annotations: null,
    fill_pattern: null,
    parent_dataset_ids: [],
    capabilities: null,
    provenance: null,
    ...overrides,
  } as unknown as WorkspaceObject;
}

const targets = (obj: WorkspaceObject) =>
  viewportsForObject(obj).map((t) => t.viewport);

describe('viewportsForObject', () => {
  it('routes spatial objects to the map', () => {
    const obj = makeObject({
      dimensions: { spatial: { geometry_column: 'geom' } } as never,
    });
    expect(targets(obj)).toContain('map');
  });

  it('routes temporal objects to the timeline', () => {
    const obj = makeObject({
      dimensions: { temporal: { timestamp_column: 'ts' } } as never,
    });
    expect(targets(obj)).toContain('timeline');
    expect(targets(obj)).not.toContain('map');
  });

  it('routes structured objects to the data table', () => {
    const obj = makeObject({ structure: 'structured' });
    expect(targets(obj)).toContain('data-table');
  });

  it('routes unstructured and blob objects to artifacts', () => {
    expect(targets(makeObject({ structure: 'unstructured' }))).toContain('artifacts');
    expect(targets(makeObject({ structure: 'blob' }))).toContain('artifacts');
    expect(targets(makeObject({ structure: 'structured' }))).not.toContain('artifacts');
  });

  it('storage and lifecycle facts do not create viewport routes', () => {
    // Iceberg + streaming, but no dimensions and no structure: nothing to
    // open — managed/streaming are badges, not destinations.
    const obj = makeObject({
      table_format: 'iceberg',
      fill_pattern: 'streaming',
    });
    expect(targets(obj)).toEqual([]);
  });

  it('a spatial+temporal structured object routes to all three data viewports', () => {
    const obj = makeObject({
      structure: 'structured',
      dimensions: {
        spatial: { geometry_column: 'geom' },
        temporal: { timestamp_column: 'ts' },
      } as never,
    });
    const t = targets(obj);
    expect(t).toEqual(expect.arrayContaining(['map', 'timeline', 'data-table']));
    expect(t).not.toContain('artifacts');
  });

  it('each target carries the viewport state needed to open the object', () => {
    const obj = makeObject({ structure: 'unstructured' });
    const artifactTarget = viewportsForObject(obj).find(
      (t) => t.viewport === 'artifacts',
    );
    expect(artifactTarget?.state).toEqual({ objectId: 'obj-1' });

  });

  it('derives from source fields even when wire capabilities are stale', () => {
    // Wire flags say nothing is possible; dimensions say spatial.
    const obj = makeObject({
      dimensions: { spatial: { geometry_column: 'geom' } } as never,
      capabilities: { is_spatial: false } as never,
    });
    expect(targets(obj)).toContain('map');
  });
});
