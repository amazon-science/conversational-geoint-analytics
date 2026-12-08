import { test, expect, type Page, type Route } from '@playwright/test';
import {
  ENTER_WORKSPACE_TIMEOUT_MS,
  cleanupWorkspace,
  enterWorkspace,
  openChatInput,
} from './flows/_invariants';

/**
 * E2E: the agent can see the map.
 *
 * Turn 1 scripts the agent's `ui.show(dataset, style="heatmap")`: three
 * `ui_action` events, exactly what the sandbox SDK emits once Xylem accepts
 * them. The stream is held open (no terminal) until the browser reports what
 * it drew to `PUT /executions/{id}/ui-state` — the report `ui.state()` waits
 * for. Turn 2 is the user's follow-up; its submission must carry the map as
 * the browser now shows it in `params.ui_state`, which Entmoot hands the agent
 * as a `<map_state>` block.
 *
 * Only the agent's event stream and the dataset's HTTP responses are scripted;
 * the chat session, the store pipeline, the map viewport and the reporter are
 * the real app.
 */

const DATASET_ID = 'e2e-map-state-routes';
const DATASET_TITLE = 'E2E Shipping Routes';
const FEATURES = [
  [-77.04, 38.9],
  [-77.02, 38.91],
  [-77.0, 38.92],
].map(([lon, lat], i) => ({
  type: 'Feature',
  id: `f${i}`,
  geometry: { type: 'Point', coordinates: [lon, lat] },
  properties: { speed: 10 + i },
}));

interface LayerReport {
  dataset_id: string;
  title?: string | null;
  style?: string;
  weight_field?: string | null;
  feature_count?: number | null;
  loading?: boolean;
}
interface MapReport {
  viewport_id: string;
  active?: boolean;
  width?: number | null;
  center?: number[] | null;
  zoom?: number | null;
  bounds?: number[] | null;
  layers?: LayerReport[];
}
interface Snapshot {
  maps?: MapReport[];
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
        dimensions: { spatial: { geometry_type: 'point' } },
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

/** The layer the agent drew, as a report must describe it. */
function expectRoutesLayer(layers: LayerReport[] | undefined): void {
  expect(layers?.map((l) => l.dataset_id)).toContain(DATASET_ID);
  const layer = layers!.find((l) => l.dataset_id === DATASET_ID)!;
  expect(layer).toMatchObject({
    title: DATASET_TITLE,
    style: 'heatmap',
    weight_field: 'speed',
    feature_count: FEATURES.length,
    loading: false,
  });
}

test.describe('The agent sees the map', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS + 90_000 });

  let workspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('after ui.show, the browser reports the drawn layer and the next turn carries it', async ({
    page,
  }) => {
    await mockDataset(page);

    const submissions: Array<{ params: { session_id?: string; ui_state?: Snapshot } }> = [];
    const reports: Array<{ applied_ui_actions: number; state: Snapshot }> = [];
    const execIds = ['e2e-mapstate-1', 'e2e-mapstate-2'];
    let chatId = 'unknown-chat';

    await page.route('**/entmoot/api/v1/executions', async (route: Route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const body = route.request().postDataJSON();
      submissions.push(body);
      chatId = body?.params?.session_id ?? chatId;
      const executionId = execIds[submissions.length - 1];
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

    // Turn 1: the agent shows the dataset as a heatmap and fits the map.
    const turnOne = execIds[0];
    const opening = [
      {
        type: 'response_start',
        response_id: turnOne,
        request_id: `req-${turnOne}`,
        chat_id: '__CHAT__',
        task: 'chat',
        model_id: 'e2e-mock-model',
      },
      { type: 'content', response_id: turnOne, content: 'Drawing the routes.' },
      {
        type: 'ui_action',
        response_id: turnOne,
        action: 'set_active_dataset',
        params: { dataset_id: DATASET_ID },
      },
      {
        type: 'ui_action',
        response_id: turnOne,
        action: 'set_layer_style',
        params: { dataset_id: DATASET_ID, style: 'heatmap', weight_field: 'speed' },
      },
      { type: 'ui_action', response_id: turnOne, action: 'fit_to_data', params: {} },
    ];
    let served = 0;
    await page.route(`**/entmoot/api/v1/executions/${turnOne}/events*`, async (route) => {
      const settled = reports.some((r) => r.applied_ui_actions >= 3);
      if (served === 0) {
        served = opening.length;
        const events = opening.map((e) => (e.chat_id ? { ...e, chat_id: chatId } : e));
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: sse(events, 1) });
      }
      // Held open (empty reconnects) until ui.state() would have its answer.
      const tail = settled
        ? [{ type: 'response_end', response_id: turnOne, chat_id: chatId, status: 'completed', metadata: {} }]
        : [];
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse(tail, served + 1),
      });
    });
    await page.route(`**/entmoot/api/v1/executions/${turnOne}/status`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ execution_id: turnOne, status: 'running' }),
      }),
    );
    await page.route(`**/entmoot/api/v1/executions/${turnOne}/ui-state`, async (route) => {
      expect(route.request().method()).toBe('PUT');
      reports.push(route.request().postDataJSON());
      await route.fulfill({ status: 204, body: '' });
    });

    // Turn 2: the follow-up; its stream just completes.
    const turnTwo = execIds[1];
    await page.route(`**/entmoot/api/v1/executions/${turnTwo}/events*`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse(
          [
            {
              type: 'response_start',
              response_id: turnTwo,
              request_id: `req-${turnTwo}`,
              chat_id: chatId,
              task: 'chat',
              model_id: 'e2e-mock-model',
            },
            { type: 'content', response_id: turnTwo, content: 'The routes heatmap is on the map.' },
            { type: 'response_end', response_id: turnTwo, chat_id: chatId, status: 'completed', metadata: {} },
          ],
          1,
        ),
      }),
    );

    workspaceId = await enterWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });

    const input = await openChatInput(page, 'chat');
    await input.fill('Show the shipping routes as a heatmap');
    await input.press('Enter');

    // Mid-turn: the browser reports every applied action with the drawn layer.
    await expect
      .poll(() => reports.filter((r) => r.applied_ui_actions >= 3).length, {
        message: 'the browser must report its map after applying the three UI actions',
        timeout: 30_000,
      })
      .toBeGreaterThan(0);
    await expect
      .poll(
        () => {
          const latest = reports[reports.length - 1];
          const map = latest?.state.maps?.find((m) =>
            m.layers?.some((l) => l.dataset_id === DATASET_ID && !l.loading),
          );
          return map ? 'drawn' : 'not yet';
        },
        { message: 'the report must settle on the loaded layer', timeout: 30_000 },
      )
      .toBe('drawn');
    const latest = reports[reports.length - 1];
    const drawn = latest.state.maps!.find((m) =>
      m.layers?.some((l) => l.dataset_id === DATASET_ID),
    )!;
    expectRoutesLayer(drawn.layers);
    expect(drawn.active).toBe(true);
    expect(drawn.width).toBeGreaterThan(0);
    expect(drawn.bounds).toHaveLength(4);

    // The turn completes once the report is in (the agent read ui.state()).
    await expect(page.getByText('Drawing the routes.').first()).toBeVisible({ timeout: 30_000 });

    // Turn 2: the follow-up carries the map as the browser now shows it.
    const followUp = await openChatInput(page, 'chat');
    await expect
      .poll(() => followUp.isEnabled(), { timeout: 30_000 })
      .toBe(true);
    await followUp.fill("What's on the map right now?");
    await followUp.press('Enter');
    await expect.poll(() => submissions.length, { timeout: 30_000 }).toBe(2);

    expect(submissions[0].params.ui_state, 'turn 1 is sent with the map state too').toBeDefined();
    const second = submissions[1].params.ui_state!;
    const shown = second.maps!.find((m) =>
      m.layers?.some((l) => l.dataset_id === DATASET_ID),
    );
    expect(shown, 'the follow-up must name the layer already on the map').toBeDefined();
    expectRoutesLayer(shown!.layers);
    expect(shown!.center).toHaveLength(2);
    expect(shown!.zoom).toEqual(expect.any(Number));
    await expect(page.getByText('The routes heatmap is on the map.').first()).toBeVisible({
      timeout: 30_000,
    });
  });
});
