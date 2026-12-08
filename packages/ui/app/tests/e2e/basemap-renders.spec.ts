import { test, expect } from '@playwright/test';
import {
  cleanupWorkspace,
  enterWorkspace,
  EnterWorkspaceError,
  mapCanvasPresent,
  viewportsPresent,
} from './flows/_invariants';

/**
 * Regression guard: the basemap actually paints, not just the deck.gl overlay.
 *
 * The existing map coverage asserts the deck.gl data layers (plotted points)
 * and a non-zero canvas. None of it fails when the MapLibre basemap renders
 * nothing — which is exactly what a maplibre-gl major bump did: v6 stopped
 * inlining its web worker for bundlers, so under Next.js the basemap loaded its
 * style but its worker never fetched or parsed a single vector tile. The map
 * went blank with no error, and every existing assertion still passed.
 *
 * MapLibre fetches vector tiles from inside its worker, so those requests never
 * appear in the page's `performance` resource timings — but Playwright's
 * request events DO see worker traffic. Asserting that at least one basemap
 * vector-tile request is issued is therefore the one signal that a broken
 * renderer cannot fake: no worker → no tile request → this test fails.
 */

/**
 * A basemap vector tile is requested as `…/{z}/{x}/{y}.mvt` — three numeric
 * path segments — from inside MapLibre's worker. Match that payload shape
 * rather than the CDN host, so the guard still fires when
 * `NEXT_PUBLIC_TILE_BASE_URL` redirects tiles to a self-hosted origin. The
 * style's other assets (tiles.json, sprite, glyph `.pbf`) never take this shape
 * and are main-thread fetches, so a match means the worker ran.
 */
const TILE_URL_RE = /\/\d+\/\d+\/\d+\.mvt(?:[?#]|$)/i;

test.describe('the basemap renders', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('loads basemap vector tiles when the map viewport opens', async ({
    page,
  }, testInfo) => {
    test.setTimeout(120_000);

    // Capture basemap tile traffic — including requests made from MapLibre's
    // web worker, which page.on('request') sees but the Performance API does not.
    const tileRequests: string[] = [];
    page.on('request', (request) => {
      if (TILE_URL_RE.test(request.url())) tileRequests.push(request.url());
    });

    // The default analyst preset opens with the map viewport already present,
    // so the basemap starts loading on entry — no agent turn required.
    try {
      createdWorkspaceId = await enterWorkspace(page);
    } catch (error) {
      if (error instanceof EnterWorkspaceError) {
        createdWorkspaceId = error.workspaceId;
      }
      throw error;
    }

    await page.waitForSelector('[data-viewport-id="map"]', { timeout: 45_000 });
    await viewportsPresent(page, ['map']);

    // The viewport element exists before its WebGL drawing buffer is sized:
    // deck.gl/MapLibre create the GL context, then a post-layout resize pass
    // gives the canvas non-zero dimensions. Poll rather than read once, so a
    // cold or contended runner that sizes the canvas a beat later isn't a
    // false failure — a single-shot read here is the one flake this spec had.
    await expect
      .poll(() => mapCanvasPresent(page, 'map'), {
        timeout: 30_000,
        message: 'the map WebGL canvas never initialized with non-zero dimensions',
      })
      .toBe(true);

    // The worker requests tiles once the style + view settle. Poll rather than
    // wait a fixed interval so this stays fast when it works and only spends the
    // full budget when it is genuinely broken.
    await expect
      .poll(() => tileRequests.length, {
        timeout: 60_000,
        message:
          'the map canvas initialized but MapLibre never requested a basemap ' +
          'vector tile — the basemap is blank. A maplibre-gl major that drops ' +
          'the inlined worker without bundler worker config reproduces this.',
      })
      .toBeGreaterThan(0);

    await testInfo.attach('basemap-tile-requests', {
      body: tileRequests.slice(0, 10).join('\n') || '(none)',
      contentType: 'text/plain',
    });
  });
});
