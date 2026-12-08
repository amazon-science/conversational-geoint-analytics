import { test, expect, type Page } from '@playwright/test';
import {
  cleanupWorkspace,
  ENTER_WORKSPACE_TIMEOUT_MS,
  enterWorkspace,
  seedWorkspaceLayout,
} from './flows/_invariants';

/**
 * E2E coverage for #492 — per-map presentation state.
 *
 * Each map viewport owns its own layers/camera under its layout node's
 * `state.mapState` (schemaVersion 1); there is no global "map layers"
 * source that both maps would share.
 *
 * Checks:
 *  1. Two map viewports with DISJOINT layer sets survive a hard refresh —
 *     each map restores exactly its own layers (left ≠ right, no bleed).
 *  2. Workspace switch does not leak map state: a second workspace with a
 *     map that has NO layers still shows no layers after visiting the
 *     first (layered) workspace and switching back and forth.
 *
 * Layouts with per-node mapState are seeded into the workspace-state store
 * (seedWorkspaceLayout), then verified through the RENDERED UI (each map's own
 * "Layers (n)" toggle + panel entries) after a fresh load — i.e. the read path
 * (readMapState → per-viewport layers) is exercised end-to-end.
 * Dataset data fetches are mocked at the Xylem boundary so layer presence
 * doesn't depend on cluster datasets existing.
 *
 * Manual-check note (not automatable here): agent-driven layer addition
 * targeting a specific map requires a live execution; covered by unit tests
 * for resolveOrCreateTargetMapId.
 */

const DS_LEFT = 'e2e-492-left-dataset';
const DS_RIGHT = 'e2e-492-right-dataset';

const TWO_MAP_LAYOUT = {
  type: 'split',
  id: 'root',
  direction: 'horizontal',
  ratio: 0.5,
  children: [
    {
      type: 'viewport',
      id: 'map-left',
      viewport: 'map',
      state: {
        mapState: {
          schemaVersion: 1,
          layers: [{ datasetId: DS_LEFT, style: 'points' }],
          camera: { longitude: 10, latitude: 50, zoom: 4 },
        },
      },
    },
    {
      type: 'viewport',
      id: 'map-right',
      viewport: 'map',
      state: {
        mapState: {
          schemaVersion: 1,
          layers: [{ datasetId: DS_RIGHT, style: 'points' }],
          camera: { longitude: -100, latitude: 35, zoom: 3 },
        },
      },
    },
  ],
};

/** Neutralize dataset fetches for the fake layer ids. */
async function mockDatasetData(page: Page) {
  for (const id of [DS_LEFT, DS_RIGHT]) {
    await page.route(`**/xylem/api/v1/datasets/${id}/data*`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dataset_id: id,
          workspace_id: 'e2e',
          structure: 'structured',
          is_spatial: true,
          data: { type: 'FeatureCollection', features: [] },
          metadata: { source: 'e2e', title: id, description: null },
        }),
      }),
    );
    await page.route(`**/xylem/api/v1/datasets/${id}`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id,
          title: id,
          source: 'e2e',
          structure: 'structured',
          dimensions: { spatial: { geometry_type: 'point' } },
          current_count: 0,
        }),
      }),
    );
  }
}

function workspaceIdFromUrl(page: Page): string {
  const id = page.url().match(/workspace\/([^/?]+)/)?.[1];
  expect(id, 'expected to be inside a workspace').toBeTruthy();
  return id!;
}

/** The map node's Layers toggle + open panel entries, scoped to one map. */
async function openLayersPanel(page: Page, mapId: string) {
  const map = page.locator(`[data-viewport-id="${mapId}"]`);
  const toggle = map.locator('button', { hasText: /^Layers \(\d+\)$/ });
  await expect(toggle, `map "${mapId}" should show its Layers toggle`).toBeVisible({
    timeout: 20_000,
  });
  await toggle.click();
  return map;
}

test.describe('Per-map state persistence (#492)', () => {
  // The leak check enters two workspaces.
  test.describe.configure({ timeout: 2 * ENTER_WORKSPACE_TIMEOUT_MS });

  let createdWorkspaceIds: string[] = [];

  test.afterEach(async ({ page }) => {
    for (const id of createdWorkspaceIds) await cleanupWorkspace(page, id);
    createdWorkspaceIds = [];
  });

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    await mockDatasetData(page);
  });

  test('two maps with disjoint layers each restore their own layers after refresh', async ({
    page,
  }) => {
    await enterWorkspace(page);
    const workspaceId = workspaceIdFromUrl(page);
    createdWorkspaceIds.push(workspaceId);
    await seedWorkspaceLayout(page, workspaceId, TWO_MAP_LAYOUT);

    // Fresh load — the persistence hook rehydrates the layout and each map's
    // own state from the persisted workspace state.
    await page.goto(`/workspace/${workspaceId}`);
    await page.waitForSelector('[data-viewport-id="map-left"]', { timeout: 20_000 });
    await page.waitForSelector('[data-viewport-id="map-right"]', { timeout: 20_000 });

    // Left map: exactly its own layer.
    const left = await openLayersPanel(page, 'map-left');
    await expect(left.getByText(DS_LEFT.slice(0, 12))).toBeVisible();
    await expect(
      left.getByText(DS_RIGHT.slice(0, 12)),
      'right map layer must not bleed into the left map',
    ).toHaveCount(0);
    await expect(left.locator('button', { hasText: 'Layers (1)' })).toHaveCount(1);

    // Right map: exactly its own layer.
    const right = await openLayersPanel(page, 'map-right');
    await expect(right.getByText(DS_RIGHT.slice(0, 12))).toBeVisible();
    await expect(
      right.getByText(DS_LEFT.slice(0, 12)),
      'left map layer must not bleed into the right map',
    ).toHaveCount(0);
    await expect(right.locator('button', { hasText: 'Layers (1)' })).toHaveCount(1);
  });

  test('workspace switch does not leak map layers into another workspace', async ({
    page,
  }) => {
    // Workspace A: the two-map layered layout from the previous test.
    await enterWorkspace(page);
    const workspaceA = workspaceIdFromUrl(page);
    createdWorkspaceIds.push(workspaceA);

    // Workspace B: fresh, with one EMPTY map.
    await enterWorkspace(page, 'E2E 492 Leak Check');
    const workspaceB = workspaceIdFromUrl(page);
    createdWorkspaceIds.push(workspaceB);
    expect(workspaceB).not.toBe(workspaceA);

    await seedWorkspaceLayout(page, workspaceA, TWO_MAP_LAYOUT);
    await seedWorkspaceLayout(page, workspaceB, {
      type: 'viewport',
      id: 'map-solo',
      viewport: 'map',
    });

    // Visit A (maps render with layers), then switch to B.
    await page.goto(`/workspace/${workspaceA}`);
    await page.waitForSelector('[data-viewport-id="map-left"]', { timeout: 20_000 });
    await openLayersPanel(page, 'map-left');

    await page.goto(`/workspace/${workspaceB}`);
    await page.waitForSelector('[data-viewport-id="map-solo"]', { timeout: 20_000 });

    // B's map must show NO layers: the toggle only renders when a map has
    // at least one layer, so its absence is the no-leak assertion.
    const soloMap = page.locator('[data-viewport-id="map-solo"]');
    await expect(soloMap.locator('canvas').first()).toBeVisible({ timeout: 20_000 });
    await expect(
      soloMap.locator('button', { hasText: /^Layers \(\d+\)$/ }),
      "workspace A's map layers leaked into workspace B",
    ).toHaveCount(0);

    // And switching BACK to A still restores its per-map layers.
    await page.goto(`/workspace/${workspaceA}`);
    await page.waitForSelector('[data-viewport-id="map-right"]', { timeout: 20_000 });
    const right = await openLayersPanel(page, 'map-right');
    await expect(right.getByText(DS_RIGHT.slice(0, 12))).toBeVisible();
  });
});
