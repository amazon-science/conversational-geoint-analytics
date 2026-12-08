import { test, expect, type Page, type Route } from '@playwright/test';
import {
  ENTER_WORKSPACE_TIMEOUT_MS,
  cleanupWorkspace,
  enterWorkspace,
  openChatInput,
} from './flows/_invariants';

/**
 * E2E: the heatmap style paints overlap heat: tracks (lines) that share a lane
 * glow hottest there, overlapping zones (polygons) get hotter where they stack,
 * and the agent's map state says how many features it drew.
 *
 * The agent's turn is scripted (`ui_action` events exactly as the sandbox SDK
 * emits them once Xylem accepts them): show the tracks and zones as a heatmap.
 * The stream stays open until the browser reports the map to
 * `PUT /executions/{id}/ui-state`; that report must carry `drawn_count` equal
 * to the number of features loaded (not samples).
 *
 * Only the agent's stream and the dataset's HTTP responses are scripted; the
 * chat pipeline, the map viewport and the reporter are the real app.
 *
 * Record the demo: `DEMO=1 npx playwright test map-heatmap-overlap --project=chromium`.
 */

const DEMO = !!process.env.DEMO;
if (DEMO) {
  test.use({ video: { mode: 'on', size: { width: 1440, height: 900 } } });
}

const DATASET_ID = 'e2e-heatmap-overlap';
const DATASET_TITLE = 'E2E Lanes and Gale Zones';
const PORT = [-76.45, 39.1];
// Synthetic AIS-like tracks converging into a port: they share the final
// approach, so that lane carries the most traffic.
const TRACKS = [
  [-77.1, 38.55],
  [-76.95, 38.4],
  [-77.35, 38.8],
  [-76.2, 38.45],
  [-77.2, 39.4],
].map(([lon, lat], i) => ({
  type: 'Feature',
  id: `track${i}`,
  geometry: { type: 'LineString', coordinates: [[lon, lat], [-76.75, 38.9], PORT] },
  properties: { depth: 1 },
}));
// Overlapping gale-warning zones: the middle of the stack is covered by all three.
const ZONES = [
  [-77.6, 39.5],
  [-77.5, 39.55],
  [-77.55, 39.45],
].map(([lon, lat], i) => ({
  type: 'Feature',
  id: `zone${i}`,
  geometry: {
    type: 'Polygon',
    coordinates: [
      [
        [lon, lat],
        [lon + 0.25, lat],
        [lon + 0.25, lat + 0.2],
        [lon, lat + 0.2],
        [lon, lat],
      ],
    ],
  },
  properties: { depth: 1 },
}));
const FEATURES = [...TRACKS, ...ZONES];

interface LayerReport {
  dataset_id: string;
  style?: string;
  feature_count?: number | null;
  drawn_count?: number | null;
  loading?: boolean;
}
interface Snapshot {
  maps?: Array<{ layers?: LayerReport[] }>;
}

/**
 * Saturated pixels in the map's rendered output. The basemap is pale grey, so a
 * painted heat ramp (blue through red) shows up here and a blank canvas does not;
 * a HeatmapLayer that fails to get its WebGL2 float textures draws nothing.
 */
async function heatPixels(page: Page): Promise<number> {
  const png = await page.locator('[data-map-rendered-layer-count]').first().screenshot();
  return page.evaluate(async (b64) => {
    const img = new Image();
    img.src = `data:image/png;base64,${b64}`;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = img.width;
    canvas.height = img.height;
    const ctx = canvas.getContext('2d')!;
    ctx.drawImage(img, 0, 0);
    const { data } = ctx.getImageData(0, 0, img.width, img.height);
    let count = 0;
    for (let i = 0; i < data.length; i += 4) {
      const spread = Math.max(data[i], data[i + 1], data[i + 2]) -
        Math.min(data[i], data[i + 1], data[i + 2]);
      if (spread > 60) count++;
    }
    return count;
  }, png.toString('base64'));
}

async function caption(page: Page, text: string, holdMs = 1500): Promise<void> {
  if (!DEMO) return;
  await page.evaluate((t) => {
    let el = document.getElementById('__demo_caption');
    if (!el) {
      el = document.createElement('div');
      el.id = '__demo_caption';
      Object.assign(el.style, {
        position: 'fixed',
        top: '0',
        left: '0',
        right: '0',
        zIndex: '2147483647',
        padding: '10px 16px',
        font: '600 18px/1.3 system-ui, sans-serif',
        color: '#fff',
        background: 'rgba(17, 24, 39, 0.88)',
        textAlign: 'center',
        pointerEvents: 'none',
      });
      document.body.appendChild(el);
    }
    el.textContent = t;
  }, text);
  await page.waitForTimeout(holdMs);
}

function sse(events: Array<Record<string, unknown>>, firstSequence: number): string {
  return events
    .map(
      (e, i) =>
        `event: message\ndata: ${JSON.stringify({ sequence: firstSequence + i, ...e })}\n\n`,
    )
    .join('');
}

async function mockDataset(page: Page): Promise<void> {
  await page.route(`**/xylem/api/v1/datasets/${DATASET_ID}`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: DATASET_ID,
        title: DATASET_TITLE,
        source: 'e2e',
        structure: 'structured',
        dimensions: { spatial: { geometry_type: 'mixed' } },
        current_count: FEATURES.length,
      }),
    }),
  );
  await page.route(`**/xylem/api/v1/datasets/${DATASET_ID}/data*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        dataset_id: DATASET_ID,
        workspace_id: 'e2e',
        structure: 'structured',
        is_spatial: true,
        data: { type: 'FeatureCollection', features: FEATURES },
        metadata: { source: 'e2e', title: DATASET_TITLE, description: null },
      }),
    }),
  );
}

test.describe('Overlap heat', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS + 90_000 });

  let workspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('overlapping tracks and zones glow hotter and the map state reports drawn = loaded', async ({ page }) => {
    await mockDataset(page);

    const reports: Array<{ applied_ui_actions: number; state: Snapshot }> = [];
    const executionId = 'e2e-heatmap-overlap-1';
    let chatId = 'unknown-chat';

    await page.route('**/entmoot/api/v1/executions', async (route: Route) => {
      if (route.request().method() !== 'POST') return route.continue();
      chatId = route.request().postDataJSON()?.params?.session_id ?? chatId;
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({
          execution_id: executionId,
          status: 'queued',
          events_url: `/entmoot/api/v1/executions/${executionId}/events`,
        }),
      });
    });

    const opening = [
      {
        type: 'response_start',
        response_id: executionId,
        request_id: `req-${executionId}`,
        chat_id: '__CHAT__',
        task: 'chat',
        model_id: 'e2e-mock-model',
      },
      { type: 'content', response_id: executionId, content: 'Heat-mapping the lanes and gale zones.' },
      {
        type: 'ui_action',
        response_id: executionId,
        action: 'set_active_dataset',
        params: { dataset_id: DATASET_ID },
      },
      {
        type: 'ui_action',
        response_id: executionId,
        action: 'set_layer_style',
        params: { dataset_id: DATASET_ID, style: 'heatmap', weight_field: 'depth' },
      },
      { type: 'ui_action', response_id: executionId, action: 'fit_to_data', params: {} },
    ];
    let served = 0;
    await page.route(`**/entmoot/api/v1/executions/${executionId}/events*`, async (route) => {
      const settled = reports.some((r) => r.applied_ui_actions >= 3);
      if (served === 0) {
        served = opening.length;
        const events = opening.map((e) => (e.chat_id ? { ...e, chat_id: chatId } : e));
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: sse(events, 1) });
      }
      const tail = settled
        ? [{ type: 'response_end', response_id: executionId, chat_id: chatId, status: 'completed', metadata: {} }]
        : [];
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse(tail, served + 1),
      });
    });
    await page.route(`**/entmoot/api/v1/executions/${executionId}/status`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ execution_id: executionId, status: 'running' }),
      }),
    );
    await page.route(`**/entmoot/api/v1/executions/${executionId}/ui-state`, async (route) => {
      reports.push(route.request().postDataJSON());
      await route.fulfill({ status: 204, body: '' });
    });

    workspaceId = await enterWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    await caption(page, 'Load ship tracks and gale-warning zones');

    const input = await openChatInput(page, 'chat');
    await input.fill('Show ship traffic and gale zones as a heatmap');
    await caption(page, 'Style it as a heatmap: overlap makes heat');
    await input.press('Enter');

    await expect
      .poll(
        () => {
          const latest = reports[reports.length - 1];
          const layer = latest?.state.maps
            ?.flatMap((m) => m.layers ?? [])
            .find((l) => l.dataset_id === DATASET_ID && !l.loading);
          return layer ? 'drawn' : 'not yet';
        },
        { message: 'the report must settle on the loaded layer', timeout: 30_000 },
      )
      .toBe('drawn');
    await expect(page.locator('[data-map-rendered-layer-count="1"]').first()).toBeVisible();
    await expect
      .poll(() => heatPixels(page), {
        message: 'the heatmap must paint a visible density, not a blank canvas',
        timeout: 20_000,
      })
      .toBeGreaterThan(500);
    await caption(page, 'Lanes glow hottest where tracks overlap', 4500);
    await caption(page, 'Overlapping zones get hotter where they stack', 4000);

    const layer = reports[reports.length - 1].state
      .maps!.flatMap((m) => m.layers ?? [])
      .find((l) => l.dataset_id === DATASET_ID)!;
    expect(layer).toMatchObject({
      style: 'heatmap',
      feature_count: FEATURES.length,
      drawn_count: FEATURES.length,
    });
    await caption(
      page,
      `The agent's map state reports ${layer.drawn_count} drawn of ${layer.feature_count} loaded`,
      6000,
    );
  });
});
