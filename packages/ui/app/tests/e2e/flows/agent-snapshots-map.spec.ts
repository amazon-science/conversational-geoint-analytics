import { test, expect, type Response } from '@playwright/test';
import {
  cleanupWorkspace,
  EnterWorkspaceError,
  latestAssistantMessageId,
  mapRendered,
  openChatInput,
  openWorkspace,
  viewportsPresent,
  waitForAssistantAnswer,
} from './_invariants';
import * as narrate from './_narrate';

/**
 * Flow: the agent draws a map, looks at a snapshot of it, and fixes
 * the view.
 *
 * The question deliberately starts from a bad view (a tight cluster framed at
 * world zoom) and asks the agent to check its work. Deterministic outcomes
 * only, never the agent's wording:
 *   - the browser answered a `capture_map_snapshot` request with a JPEG
 *     (the POST to /map-snapshots/ succeeded), so the agent received an image;
 *   - after that snapshot, the agent's stream carried another view-changing
 *     UI action (fit, zoom, restyle), i.e. it acted on what it saw.
 */

const QUESTION =
  'Create 1500 random points clustered within about 0.3 degrees of Houston ' +
  '(29.76 N, 95.36 W) and show them on the map, then zoom the map all the way ' +
  'out to the whole world. Take a snapshot of the map, tell me what you see, ' +
  'and fix the view so the points are readable.';

const VIEW_ACTIONS = new Set([
  'fit_to_bounds',
  'fit_to_data',
  'set_map_view',
  'set_layer_style',
  'set_active_dataset',
]);

interface StreamEvent {
  type?: string;
  action?: string;
}

function parseSse(body: string): StreamEvent[] {
  const events: StreamEvent[] = [];
  for (const line of body.split('\n')) {
    if (!line.startsWith('data:')) continue;
    try {
      events.push(JSON.parse(line.slice(5).trim()) as StreamEvent);
    } catch {
      // Heartbeats and partial frames are not events.
    }
  }
  return events;
}

test.describe('Flow: agent snapshots the map and fixes the view', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('takes a snapshot after drawing and changes the view in response', async ({
    page,
  }, testInfo) => {
    test.setTimeout(480_000);
    narrate.describeFlow(
      'Agent snapshots the map',
      'Open a workspace (chat + map)',
      `Ask: "${QUESTION}"`,
      'Confirm the browser answered a snapshot request with a JPEG',
      'Confirm the agent changed the view after the snapshot',
    );

    const snapshotReplies: { status: number; body: Record<string, unknown> }[] = [];
    const streams: Response[] = [];
    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('/map-snapshots/') && response.request().method() === 'POST') {
        snapshotReplies.push({
          status: response.status(),
          body: (response.request().postDataJSON() ?? {}) as Record<string, unknown>,
        });
      } else if (/\/entmoot\/api\/v1\/executions\/[^/]+\/events/.test(url)) {
        streams.push(response);
      }
    });

    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (error) {
      if (error instanceof EnterWorkspaceError) createdWorkspaceId = error.workspaceId;
      throw error;
    }
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 45_000 });
    await page.waitForSelector('[data-viewport-id="map"]', { timeout: 45_000 });
    await viewportsPresent(page, ['chat', 'map']);

    const input = await openChatInput(page, 'chat');
    const before = await latestAssistantMessageId(page);
    await input.fill(QUESTION);
    await input.press('Enter');

    const answer = await waitForAssistantAnswer(page, { afterAssistantMessageId: before });
    await mapRendered(page, 'map');
    narrate.turn(1, QUESTION, answer);

    const events = (
      await Promise.all(streams.map((s) => s.text().catch(() => '')))
    ).flatMap(parseSse);
    const actions = events.filter((e) => e.type === 'ui_action').map((e) => e.action ?? '');
    await testInfo.attach('agent-answer', { body: answer || '(empty)', contentType: 'text/plain' });
    await testInfo.attach('ui-actions', { body: actions.join('\n'), contentType: 'text/plain' });

    // The agent received a picture: the browser posted a JPEG and Entmoot took it.
    const images = snapshotReplies.filter((r) => typeof r.body.image_base64 === 'string');
    expect(
      images.length,
      `no snapshot image reached the agent; ui actions: [${actions.join(', ')}]; replies: ${JSON.stringify(
        snapshotReplies.map((r) => ({ status: r.status, error: r.body.error })),
      )}; answer: ${answer.slice(0, 400)}`,
    ).toBeGreaterThan(0);
    expect(images.every((r) => r.status === 200)).toBe(true);

    // It acted on what it saw: a view-changing action follows the first snapshot.
    const firstSnapshot = actions.indexOf('capture_map_snapshot');
    expect(firstSnapshot, `no snapshot request in the stream: ${actions.join(', ')}`).toBeGreaterThanOrEqual(0);
    expect(
      actions.slice(firstSnapshot + 1).some((a) => VIEW_ACTIONS.has(a)),
      `the agent did not change the view after its snapshot: ${actions.join(', ')}`,
    ).toBe(true);

    narrate.observed({ uiActions: actions, snapshotImages: images.length });
    await testInfo.attach('map-after-answer', {
      body: await page.locator('[data-viewport-id="map"]').screenshot(),
      contentType: 'image/png',
    });
    const first = Buffer.from(String(images[0].body.image_base64), 'base64');
    await testInfo.attach('first-snapshot', { body: first, contentType: 'image/jpeg' });
  });
});
