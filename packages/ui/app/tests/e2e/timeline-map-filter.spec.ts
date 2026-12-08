import { test, expect, type Locator, type Page } from '@playwright/test';
import {
  cleanupWorkspace,
  enterWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  seedWorkspaceLayout,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * The Timeline panel drives what the map shows.
 *
 * A timestamped point dataset (3 vessels, 24 hourly fixes each, moving east)
 * is mocked at the Xylem HTTP boundary and shown in a Map panel next to a
 * Timeline panel. Opening it in Explorer focuses it, which is how the
 * Timeline picks it up.
 *
 * The map filters on the GPU, so the DOM can't say which points are drawn.
 * The spec reads the map's own pixels instead: it counts pixels in the
 * layer's colour and their mean x. Narrowing the range must cut the count;
 * sliding playback must move the mean east, because the vessels travel east
 * over time.
 */

const DS = 'e2e-1197-tracks';
const STEPS = 24;
const VESSELS = 3;

function trackCollection() {
  const t0 = Date.parse('2026-01-01T00:00:00Z');
  const features = [];
  for (let v = 0; v < VESSELS; v++) {
    for (let s = 0; s < STEPS; s++) {
      features.push({
        type: 'Feature',
        id: `v${v}-${s}`,
        properties: { vessel: `V${v}`, ts: new Date(t0 + s * 3_600_000).toISOString() },
        geometry: { type: 'Point', coordinates: [-80 + s * 2, 20 + v * 8] },
      });
    }
  }
  return { type: 'FeatureCollection', features };
}

/**
 * The dataset as the catalogue lists it. An agent SQL output declares no time
 * column; the Timeline still detects `ts` and the map must follow it.
 */
function datasetObject(declareTimeColumn: boolean) {
  return {
    id: DS,
    title: DS,
    source: 'e2e',
    structure: 'structured',
    dimensions: {
      spatial: { geometry_type: 'point' },
      ...(declareTimeColumn ? { temporal: { timestamp_column: 'ts' } } : {}),
    },
    current_count: STEPS * VESSELS,
  };
}

async function mockDataset(page: Page, declareTimeColumn = true) {
  const OBJECT = datasetObject(declareTimeColumn);
  // Prepend the object to the real workspace listing so Explorer shows it.
  await page.route('**/xylem/api/v1/datasets?*', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    const key = Array.isArray(body.items) ? 'items' : 'data';
    body[key] = [OBJECT, ...(body[key] ?? [])];
    await route.fulfill({ response: res, body: JSON.stringify(body) });
  });
  await page.route(`**/xylem/api/v1/datasets/${DS}`, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(OBJECT) }),
  );
  await page.route(`**/xylem/api/v1/datasets/${DS}/schema*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        dataset_id: DS,
        workspace_id: 'e2e',
        columns: [
          { name: 'vessel', type: 'VARCHAR', nullable: false },
          { name: 'ts', type: 'TIMESTAMP', nullable: false },
          { name: 'geometry', type: 'GEOMETRY', nullable: false },
        ],
        geometry_column: 'geometry',
      }),
    }),
  );
  await page.route(`**/xylem/api/v1/datasets/${DS}/data*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        dataset_id: DS,
        workspace_id: 'e2e',
        structure: 'structured',
        is_spatial: true,
        data: trackCollection(),
        metadata: { source: 'e2e', title: DS, description: null },
      }),
    }),
  );
}

const LAYOUT = {
  type: 'split',
  id: 'root',
  direction: 'horizontal',
  ratio: 0.5,
  children: [
    {
      type: 'viewport',
      id: 'map-1197',
      viewport: 'map',
      state: {
        mapState: {
          schemaVersion: 1,
          layers: [{ datasetId: DS, style: 'points' }],
          camera: { longitude: -57, latitude: 28, zoom: 2.5 },
        },
      },
    },
    {
      type: 'split',
      id: 'right',
      direction: 'vertical',
      ratio: 0.5,
      children: [
        { type: 'viewport', id: 'timeline-1197', viewport: 'timeline' },
        { type: 'viewport', id: 'explorer-1197', viewport: 'explorer' },
      ],
    },
  ],
};

interface LayerPixels {
  count: number;
  meanX: number;
}

/**
 * Count the map's pixels in the first layer colour (rgb 95,138,111 at alpha
 * 180 over the light basemap: clearly greener than red and blue) and their
 * mean x, decoding the screenshot in the page so no image library is needed.
 */
async function layerPixels(page: Page, map: Locator): Promise<LayerPixels> {
  const png = (await map.locator('canvas').first().screenshot()).toString('base64');
  return page.evaluate(async (b64) => {
    const img = new Image();
    img.src = `data:image/png;base64,${b64}`;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = img.width;
    canvas.height = img.height;
    const ctx = canvas.getContext('2d')!;
    ctx.drawImage(img, 0, 0);
    const { data, width } = ctx.getImageData(0, 0, img.width, img.height);
    let count = 0;
    let sumX = 0;
    for (let i = 0; i < data.length; i += 4) {
      const [r, g, b] = [data[i], data[i + 1], data[i + 2]];
      if (g - r > 20 && g - b > 10) {
        count++;
        sumX += (i / 4) % width;
      }
    }
    return { count, meanX: count ? sumX / count : 0 };
  }, png);
}

test.describe('Timeline drives the map', () => {
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS * 2,
  });

  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  for (const declared of [true, false]) {
  test(`narrowing and playing the timeline changes which points the map shows (${
    declared ? 'declared' : 'undeclared'
  } time column)`, async ({
    page,
  }, testInfo) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    await page.setViewportSize({ width: 1600, height: 900 });
    await mockDataset(page, declared);

    try {
      createdWorkspaceId = await enterWorkspace(page);
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    await seedWorkspaceLayout(page, createdWorkspaceId!, LAYOUT);
    await page.goto(`/workspace/${createdWorkspaceId}`);

    const map = page.locator('[data-viewport-id="map-1197"]');
    const timeline = page.locator('[data-viewport-id="timeline-1197"]');
    await expect(map.locator('button', { hasText: 'Layers (1)' })).toBeVisible({
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    // Open the dataset in Explorer so the Timeline picks it up.
    await page
      .locator('[data-viewport-id="explorer-1197"]')
      .getByText(DS)
      .first()
      .click({ timeout: VIEWPORT_READY_TIMEOUT_MS });
    await expect(timeline.getByText(`${STEPS * VESSELS} events`)).toBeVisible({
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    // Full range: every point drawn.
    let full: LayerPixels = { count: 0, meanX: 0 };
    await expect
      .poll(async () => (full = await layerPixels(page, map)).count, {
        timeout: VIEWPORT_READY_TIMEOUT_MS,
        message: 'map must draw the dataset points',
      })
      .toBeGreaterThan(500);
    await testInfo.attach('full-range', { body: await page.screenshot(), contentType: 'image/png' });

    // Narrow the range to its first 25%: only the western quarter remains.
    // Pull the window's end in to 25% with the keyboard: 7 × PageDown (10%)
    // and 5 × ArrowLeft (1%) from 100%.
    const windowEnd = timeline.getByRole('slider', { name: 'Window end' });
    await windowEnd.focus();
    for (let i = 0; i < 7; i++) await windowEnd.press('PageDown');
    for (let i = 0; i < 5; i++) await windowEnd.press('ArrowLeft');
    await expect(windowEnd).toHaveAttribute('aria-valuenow', '25');
    await expect(timeline.getByText(/18 \/ 72 in range/)).toBeVisible();
    let narrowed: LayerPixels = { count: 0, meanX: 0 };
    await expect
      .poll(async () => (narrowed = await layerPixels(page, map)).count, {
        message: 'narrowing the timeline range must hide points outside it',
      })
      .toBeLessThan(full.count * 0.5);
    expect(narrowed.count, 'points inside the range stay drawn').toBeGreaterThan(0);
    await testInfo.attach('narrowed', { body: await page.screenshot(), contentType: 'image/png' });

    // Play: the 25% window slides forward, so the drawn points move east.
    await timeline.getByTitle('Play').click();
    await expect
      .poll(async () => (await layerPixels(page, map)).meanX, {
        // Well inside the ~7.5s run from 25% to the end, so this sees the map
        // move while playback runs, not just its final frame.
        timeout: 4_000,
        message: 'playback must move the visible points east as time advances',
      })
      .toBeGreaterThan(narrowed.meanX + 50);
    await expect(timeline.getByTitle('Pause'), 'the map moved mid-playback').toBeVisible();
    await testInfo.attach('playing', { body: await page.screenshot(), contentType: 'image/png' });
    const playing = await layerPixels(page, map);
    expect(
      playing.count,
      'a sliding window keeps hiding old points instead of piling them up',
    ).toBeLessThan(full.count * 0.6);

    expect(pageErrors).toEqual([]);
  });
  }
});
