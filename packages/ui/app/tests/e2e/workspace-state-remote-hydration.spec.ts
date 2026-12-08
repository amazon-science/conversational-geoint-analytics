import { test, expect, type Page } from '@playwright/test';
import { openWorkspace } from './flows/_invariants';

/**
 * E2E regression for the workspace-state GET double-parse bug (#492 follow-up).
 *
 * ValkeySecondaryStorage.get() already JSON-parses and returns an OBJECT.
 * The GET route used to JSON.parse() it AGAIN — which coerced the object to
 * "[object Object]", threw, was swallowed, and returned null for EVERY stored
 * layout. Remote hydration silently never worked; the app only ever restored
 * from localStorage (same-browser). That broke cross-device / cleared-cache
 * restore, which the localStorage-fallback specs (map-state-persistence)
 * explicitly do NOT cover.
 *
 * This proves the REMOTE path end-to-end:
 *   1. PUT a distinct layout to /api/workspace-state (lands in Valkey).
 *   2. GET it back directly — must be the stored object, not null.
 *   3. Wipe localStorage (simulate a different device: no local fallback),
 *      reload, and assert the map hydrates the remote-stored camera.
 *
 * Asserted through the rendered map readout, so the whole
 * GET → useWorkspacePersistence → completeLayoutHydration → map path runs.
 */

const MAP_ID = 'map-remote-hydrate';
// A deliberately unusual camera so a match can only come from THIS payload,
// never a default preset.
const CAMERA = { longitude: 12.34, latitude: 56.78, zoom: 7.25, pitch: 0, bearing: 0 };

const REMOTE_LAYOUT = {
  layout_tree: {
    type: 'viewport',
    id: MAP_ID,
    viewport: 'map',
    state: {
      mapState: { schemaVersion: 1, layers: [], camera: CAMERA },
    },
  },
  annotations: [],
  preset_name: null,
};

function baseFromUrl(page: Page): string {
  return page.url().split('/workspace')[0];
}

function workspaceIdFromUrl(page: Page): string {
  const id = page.url().match(/workspace\/([^/?]+)/)?.[1];
  expect(id, 'expected to be inside a workspace').toBeTruthy();
  return id!;
}

/** The map readout renders "lat, lon | z<zoom> | n ds" once the camera settles. */
async function readCamera(page: Page, mapId: string) {
  const map = page.locator(`[data-viewport-id="${mapId}"]`);
  await expect(map.locator('canvas').first()).toBeVisible({ timeout: 20_000 });
  const readout = map.locator('text=/[-\\d.]+,\\s*[-\\d.]+\\s*\\|\\s*z[\\d.]+/');
  await expect(readout).toBeVisible({ timeout: 20_000 });
  const text = (await readout.first().innerText()).trim();
  const m = text.match(/([-\d.]+),\s*([-\d.]+)\s*\|\s*z([\d.]+)/);
  expect(m, `map readout did not parse: "${text}"`).toBeTruthy();
  return { lat: parseFloat(m![1]), lon: parseFloat(m![2]), zoom: parseFloat(m![3]) };
}

test.describe('workspace-state remote hydration (GET double-parse regression)', () => {
  test('restores map state from the remote store with localStorage cleared', async ({
    page,
  }) => {
    await openWorkspace(page);
    const workspaceId = workspaceIdFromUrl(page);
    const base = baseFromUrl(page);

    // 1. PUT the distinct layout to the remote store (session cookie carried).
    const put = await page.request.put(
      `${base}/api/workspace-state/${workspaceId}`,
      { data: REMOTE_LAYOUT },
    );
    expect(put.status(), 'remote PUT should persist to Valkey').toBe(204);

    // 2. Direct GET must return the stored object, not null. This is the exact
    //    contract the double-parse broke.
    const get = await page.request.get(
      `${base}/api/workspace-state/${workspaceId}`,
    );
    expect(get.status()).toBe(200);
    const body = await get.json();
    expect(
      body,
      'GET returned null — the double-parse regression is back',
    ).not.toBeNull();
    expect(body.layout_tree?.id).toBe(MAP_ID);
    expect(body.layout_tree?.state?.mapState?.camera?.zoom).toBeCloseTo(
      CAMERA.zoom,
      3,
    );

    // 3. Simulate a different device: no localStorage copy exists, so restore
    //    can ONLY come from the remote GET. Clear everything, then reload.
    await page.evaluate(() => window.localStorage.clear());
    await page.reload({ waitUntil: 'domcontentloaded' });

    await page.waitForSelector(`[data-viewport-id="${MAP_ID}"]`, {
      timeout: 20_000,
    });
    const cam = await readCamera(page, MAP_ID);
    expect(cam.lat).toBeCloseTo(CAMERA.latitude, 1);
    expect(cam.lon).toBeCloseTo(CAMERA.longitude, 1);
    expect(cam.zoom).toBeCloseTo(CAMERA.zoom, 1);

    // 4. And it hydrated from REMOTE, not a local copy: localStorage was empty
    //    at reload. (The app may re-cache it afterward; that's fine — the
    //    point is the restore did not depend on a pre-existing local copy.)
  });

  test.afterEach(async ({ page }) => {
    // Remove the test layout from Valkey so we don't leave state behind.
    try {
      const wsId = page.url().match(/workspace\/([^/?]+)/)?.[1];
      if (wsId) {
        await page.request.delete(
          `${baseFromUrl(page)}/api/workspace-state/${wsId}`,
        );
      }
    } catch {
      // best-effort cleanup
    }
  });
});
