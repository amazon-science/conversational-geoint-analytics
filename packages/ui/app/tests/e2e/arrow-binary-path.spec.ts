import { test, expect, type Page } from '@playwright/test';
import {
  cleanupWorkspace,
  enterWorkspace,
  seedWorkspaceLayout,
} from './flows/_invariants';

/**
 * E2E coverage for #620 — only Point datasets take the binary Arrow path.
 *
 * The binary path renders each row as a ScatterplotLayer position, so it is
 * only valid for pure Point data. The map gates the Arrow IPC request on
 * the already-loaded GeoJSON: a large all-Point dataset requests
 * GET /datasets/{id}/data/arrow; a large POLYGON dataset must never issue
 * that request (it stays on the GeoJSON path — previously polygons were
 * painted as zero-filled points).
 *
 * Asserted at the network boundary (request presence/absence to the Arrow
 * endpoint), not deck.gl internals. Datasets are mocked at the Xylem HTTP
 * boundary with > BINARY_LAYER_THRESHOLD (5000) features; the map layer is
 * driven by seeding per-map v1 state (the #492 mechanism) and loading it.
 *
 * Row-level validation inside arrowToBinaryPoints (mixed geometry types,
 * out-of-range coordinates, missing columns) is unit-tested; this spec pins
 * the request-gating contract only.
 */

const POINT_DS = 'e2e-620-points';
const POLY_DS = 'e2e-620-polygons';
const FEATURES = 5200; // > BINARY_LAYER_THRESHOLD (5000)

function featureCollection(kind: 'point' | 'polygon') {
  const features = [];
  for (let i = 0; i < FEATURES; i++) {
    const lon = -170 + (i % 340) + 0.25;
    const lat = -80 + (i % 160) + 0.25;
    features.push({
      type: 'Feature',
      id: `f-${i}`,
      properties: { idx: i },
      geometry:
        kind === 'point'
          ? { type: 'Point', coordinates: [lon, lat] }
          : {
              type: 'Polygon',
              coordinates: [
                [
                  [lon, lat],
                  [lon + 0.1, lat],
                  [lon + 0.1, lat + 0.1],
                  [lon, lat + 0.1],
                  [lon, lat],
                ],
              ],
            },
    });
  }
  return { type: 'FeatureCollection', features };
}

async function mockDataset(page: Page, id: string, kind: 'point' | 'polygon') {
  const geojson = JSON.stringify({
    dataset_id: id,
    workspace_id: 'e2e',
    structure: 'structured',
    is_spatial: true,
    data: featureCollection(kind),
    metadata: { source: 'e2e', title: id, description: null },
  });
  await page.route(`**/xylem/api/v1/datasets/${id}`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id,
        title: id,
        source: 'e2e',
        structure: 'structured',
        dimensions: {
          spatial: { geometry_type: kind },
        },
        current_count: FEATURES,
      }),
    }),
  );
  await page.route(`**/xylem/api/v1/datasets/${id}/data*`, (route) => {
    // The Arrow sub-path is handled by its own route (registered later, so
    // it wins); this serves the JSON/GeoJSON endpoint.
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: geojson,
    });
  });
  // Inert Arrow endpoint — the assertion is on whether the RE QUEST fires;
  // an empty/invalid buffer just falls back to GeoJSON rendering.
  await page.route(`**/xylem/api/v1/datasets/${id}/data/arrow*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/vnd.apache.arrow.stream',
      body: Buffer.alloc(0),
    }),
  );
}

/** A single-map layout bound to the dataset (per-map v1 state, #492). */
function mapLayout(datasetId: string) {
  return {
    type: 'viewport',
    id: 'map-620',
    viewport: 'map',
    state: {
      mapState: {
        schemaVersion: 1,
        layers: [{ datasetId, style: 'points' }],
        camera: { longitude: 0, latitude: 20, zoom: 2 },
      },
    },
  };
}

let createdWorkspaceId: string | null = null;

function runScenario(kind: 'point' | 'polygon', datasetId: string) {
  return async ({ page }: { page: Page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    await mockDataset(page, datasetId, kind);

    const arrowRequests: string[] = [];
    page.on('request', (req) => {
      if (req.url().includes(`/datasets/${datasetId}/data/arrow`)) {
        arrowRequests.push(req.url());
      }
    });

    createdWorkspaceId = await enterWorkspace(page);
    expect(createdWorkspaceId).toBeTruthy();
    await seedWorkspaceLayout(page, createdWorkspaceId!, mapLayout(datasetId));
    await page.goto(`/workspace/${createdWorkspaceId}`);

    // The map rendered its layer (toggle present) — data is loaded.
    const map = page.locator('[data-viewport-id="map-620"]');
    await expect(map.locator('canvas').first()).toBeVisible({ timeout: 20_000 });
    await expect(
      map.locator('button', { hasText: 'Layers (1)' }),
    ).toBeVisible({ timeout: 20_000 });

    if (kind === 'point') {
      // Large all-Point dataset: the binary path is desired — the Arrow
      // request must fire.
      await expect
        .poll(() => arrowRequests.length, {
          timeout: 20_000,
          message: 'point dataset above threshold must request the Arrow endpoint',
        })
        .toBeGreaterThan(0);
    } else {
      // Large polygon dataset: the GeoJSON gate rejects the binary path —
      // the Arrow request must NEVER fire. Give a generous settle window so
      // a late (async) request would still be caught.
      await page.waitForTimeout(5_000);
      expect(
        arrowRequests,
        'polygon dataset must not take the binary Arrow path',
      ).toEqual([]);
    }
  };
}

test.describe('Binary Arrow path gating (#620)', () => {
  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test(
    'large point dataset requests the Arrow endpoint',
    runScenario('point', POINT_DS),
  );
  test(
    'large polygon dataset never requests the Arrow endpoint',
    runScenario('polygon', POLY_DS),
  );
});
