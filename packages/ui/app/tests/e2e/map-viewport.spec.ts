import { test, expect, type Page } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  seedWorkspaceLayout,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Map viewport rendering tests — verifies luma.gl/deck.gl initialize
 * without version conflicts and the map canvas renders successfully.
 */

test.describe('Map viewport', () => {
  // Cold entry + the extra layout-reset reload below can exceed the 60s project
  // default; budget one entry plus one more viewport wait. Degraded entries are
  // recovered by the project's `retries: 2` (re-runs beforeEach, fresh mint).
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS,
  });

  let createdWorkspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    const runtimeErrors: string[] = [];
    page.on('pageerror', (err) => runtimeErrors.push(err.message));

    // Enter (or create) a workspace and wait for a viewport — shared helper owns
    // the cold-env timeout + read-after-create reload that this used to flake on.
    try {
      createdWorkspaceId = await enterWorkspace(page, 'Map E2E Workspace');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }

    // Set layout to a single map viewport
    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    if (workspaceId) {
      const mapLayout = { type: 'viewport', id: 'map-test', viewport: 'map' };
      const baseUrl = page.url().split('/workspace')[0];
      await page.request.put(`${baseUrl}/api/workspace-state/${workspaceId}`, {
        data: { layout_tree: mapLayout },
      });
      await page.reload();
      await page.waitForSelector('[data-viewport-id]', {
        timeout: VIEWPORT_READY_TIMEOUT_MS,
      });
    }

    // Fail test if luma.gl version conflict was detected
    const lumaConflict = runtimeErrors.find(
      (e) => e.includes('multiple versions detected') || e.includes('luma.gl'),
    );
    if (lumaConflict) {
      throw new Error(`luma.gl version conflict: ${lumaConflict}`);
    }
  });

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted (shared-cluster hygiene, #587/#638).
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('map viewport renders without luma.gl version conflict', async ({ page }) => {
    const runtimeErrors: string[] = [];
    page.on('pageerror', (err) => runtimeErrors.push(err.message));

    // The map viewport should be present
    const viewport = page.locator('[data-viewport-id]').first();
    await expect(viewport).toBeVisible();

    // DeckGL renders a canvas element — wait for it to appear
    const canvas = viewport.locator('canvas');
    await expect(canvas.first()).toBeVisible({ timeout: 15000 });

    // No luma.gl version conflict errors should have fired
    const lumaErrors = runtimeErrors.filter(
      (e) => e.includes('multiple versions') || e.includes('luma.gl'),
    );
    expect(lumaErrors).toHaveLength(0);
  });

  test('map viewport initializes WebGL context', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    await expect(viewport).toBeVisible();

    // Wait for at least one canvas to render (DeckGL + MapLibre both create canvases)
    const canvases = viewport.locator('canvas');
    await expect(canvases.first()).toBeVisible({ timeout: 15000 });

    // Verify we have a functional WebGL canvas (non-zero dimensions)
    const dimensions = await canvases.first().evaluate((el) => ({
      width: (el as HTMLCanvasElement).width,
      height: (el as HTMLCanvasElement).height,
    }));
    expect(dimensions.width).toBeGreaterThan(0);
    expect(dimensions.height).toBeGreaterThan(0);
  });

  test('map viewport does not show WebGL fallback message', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    await expect(viewport).toBeVisible();

    // The "WebGL is not enabled" fallback should NOT be present
    const fallback = viewport.locator('text=WebGL is not enabled');
    await expect(fallback).toHaveCount(0);
  });

  test('switching to map viewport from another type renders correctly', async ({ page }) => {
    const runtimeErrors: string[] = [];
    page.on('pageerror', (err) => runtimeErrors.push(err.message));

    // Reset to chat viewport first
    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    if (workspaceId) {
      const chatLayout = { type: 'viewport', id: 'main', viewport: 'chat' };
      const baseUrl = page.url().split('/workspace')[0];
      await page.request.put(`${baseUrl}/api/workspace-state/${workspaceId}`, {
        data: { layout_tree: chatLayout },
      });
      await page.reload();
      await page.waitForSelector('[data-viewport-id]', {
        timeout: VIEWPORT_READY_TIMEOUT_MS,
      });
    }

    // Switch to map via the viewport type selector
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    const trigger = header.locator('button').first();
    await trigger.click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });
    const mapItem = dropdown.locator('[role="menuitem"]:has-text("Map")');
    await mapItem.waitFor({ state: 'visible', timeout: 5000 });
    await mapItem.click({ force: true });

    // Canvas should appear after switching to map
    const canvas = page.locator('[data-viewport-id] canvas');
    await expect(canvas.first()).toBeVisible({ timeout: 15000 });

    // No runtime errors from luma.gl
    const lumaErrors = runtimeErrors.filter(
      (e) => e.includes('multiple versions') || e.includes('luma.gl'),
    );
    expect(lumaErrors).toHaveLength(0);
  });
});

const TOOLTIP_DATASET = 'e2e-1136-tooltip-dataset';

/** One point at the camera centre, with properties for the tooltip to show. */
async function mockTooltipDataset(page: Page) {
  await page.route(`**/xylem/api/v1/datasets/${TOOLTIP_DATASET}/data*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        dataset_id: TOOLTIP_DATASET,
        workspace_id: 'e2e',
        structure: 'structured',
        is_spatial: true,
        data: {
          type: 'FeatureCollection',
          features: [
            {
              type: 'Feature',
              id: 'p1',
              geometry: { type: 'Point', coordinates: [0, 0] },
              properties: { name: 'Centre point', kind: 'e2e' },
            },
          ],
        },
        metadata: { source: 'e2e', title: TOOLTIP_DATASET, description: null },
      }),
    }),
  );
  await page.route(`**/xylem/api/v1/datasets/${TOOLTIP_DATASET}`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: TOOLTIP_DATASET,
        title: TOOLTIP_DATASET,
        source: 'e2e',
        structure: 'structured',
        dimensions: { spatial: { geometry_type: 'point' } },
        current_count: 1,
      }),
    }),
  );
}

test.describe('Map hover tooltip (#1136)', () => {
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS,
  });

  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('hovering a point shows its tooltip inside the map', async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    await mockTooltipDataset(page);

    try {
      createdWorkspaceId = await enterWorkspace(page, 'Map Tooltip E2E');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    expect(workspaceId, 'expected to be inside a workspace').toBeTruthy();
    await seedWorkspaceLayout(page, workspaceId!, {
      type: 'viewport',
      id: 'map-tooltip',
      viewport: 'map',
      state: {
        mapState: {
          schemaVersion: 1,
          layers: [{ datasetId: TOOLTIP_DATASET, style: 'points' }],
          camera: { longitude: 0, latitude: 0, zoom: 4 },
        },
      },
    });
    await page.goto(`/workspace/${workspaceId}`);

    const canvas = page.locator('[data-viewport-id="map-tooltip"] canvas#deckgl-overlay');
    await expect(canvas).toBeVisible({ timeout: VIEWPORT_READY_TIMEOUT_MS });
    const box = (await canvas.boundingBox())!;
    const cx = box.x + box.width / 2;
    const cy = box.y + box.height / 2;

    // Approach from off the point so deck.gl sees a hover transition. Retry
    // the approach until the layer has loaded and the point is pickable.
    const tooltip = page.locator('.deck-tooltip');
    await expect(async () => {
      await page.mouse.move(cx - 100, cy - 100);
      await page.mouse.move(cx, cy, { steps: 5 });
      await expect(tooltip).toContainText('Centre point', { timeout: 1000 });
    }).toPass({ timeout: 30_000 });

    // deck.gl 9.4.0 placed the tooltip one canvas-height above the cursor —
    // rendered, but off the map. It must sit at the cursor, inside the canvas.
    const tip = (await tooltip.boundingBox())!;
    expect(tip.x).toBeGreaterThanOrEqual(cx - 1);
    expect(tip.y).toBeGreaterThanOrEqual(cy - 1);
    expect(tip.y).toBeLessThan(box.y + box.height);
  });
});
