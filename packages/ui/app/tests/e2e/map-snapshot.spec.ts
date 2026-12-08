import { test, expect, type Request } from '@playwright/test';
import { openChatInput, openWorkspace } from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * E2E coverage for the browser half of the agent's `ui.snapshot()`.
 *
 * The agent's stream is scripted (the chat session, store pipeline, map and
 * capture are real): the "agent" snapshots the map, changes the view, and
 * snapshots again. The spec checks what the agent would receive: each request
 * is answered with a real, downscaled JPEG of the live deck.gl/MapLibre map,
 * captured only after the view change before it finished, so the two pictures
 * differ. The live-agent version of this journey is
 * `flows/agent-snapshots-map.spec.ts`.
 */

const FIRST = 'a'.repeat(32);
const SECOND = 'b'.repeat(32);
const MAX_SIZE = 640;

interface SnapshotReply {
  image_base64?: string;
  media_type?: string;
  width?: number;
  height?: number;
  error?: string;
}

test.describe('Map snapshot for the agent', () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
  });

  test('answers each snapshot request with a JPEG of the current view', async ({
    page,
  }, testInfo) => {
    test.setTimeout(180_000);
    const replies = new Map<string, SnapshotReply>();
    await page.route('**/entmoot/api/v1/executions/*/map-snapshots/*', async (route) => {
      const requestId = route.request().url().split('/').pop() ?? '';
      replies.set(requestId, route.request().postDataJSON() as SnapshotReply);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ execution_id: 'e2e', request_id: requestId, delivered: true }),
      });
    });

    await mockExecution(page, {
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          { type: 'content', content: 'Let me look at the map.' },
          {
            type: 'ui_action',
            action: 'set_map_view',
            params: { longitude: -40, latitude: 20, zoom: 1.5 },
          },
          {
            type: 'ui_action',
            action: 'capture_map_snapshot',
            params: { request_id: FIRST, max_size: MAX_SIZE },
          },
          // "Too zoomed out": the agent tightens the view and checks again.
          {
            type: 'ui_action',
            action: 'set_map_view',
            params: { longitude: -95.36, latitude: 29.76, zoom: 9 },
          },
          {
            type: 'ui_action',
            action: 'capture_map_snapshot',
            params: { request_id: SECOND, max_size: MAX_SIZE },
          },
          { type: 'content', content: ' Zoomed in on Houston.' },
        ]),
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 45_000 });
    await page.waitForSelector('[data-viewport-id="map"] canvas', { timeout: 45_000 });

    const posted: Request[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/map-snapshots/')) posted.push(request);
    });
    const input = await openChatInput(page, 'chat');
    await input.fill('How does the map look?');
    await input.press('Enter');

    await expect
      .poll(() => replies.size, {
        timeout: 60_000,
        message: 'the browser never answered both snapshot requests',
      })
      .toBe(2);
    // The second capture waits behind the first (one ordered UI-action queue).
    expect(posted.map((r) => r.url().split('/').pop())).toEqual([FIRST, SECOND]);

    const images: Buffer[] = [];
    for (const id of [FIRST, SECOND]) {
      const reply = replies.get(id)!;
      expect(reply.error, `snapshot ${id} failed: ${reply.error}`).toBeFalsy();
      expect(reply.media_type).toBe('image/jpeg');
      expect(Math.max(reply.width ?? 0, reply.height ?? 0)).toBeLessThanOrEqual(MAX_SIZE);
      expect(Math.min(reply.width ?? 0, reply.height ?? 0)).toBeGreaterThan(0);
      const bytes = Buffer.from(reply.image_base64 ?? '', 'base64');
      // A JPEG (SOI marker), small enough to be cheap for the model ...
      expect(bytes.subarray(0, 3).equals(Buffer.from([0xff, 0xd8, 0xff]))).toBe(true);
      expect(bytes.length).toBeLessThan(400_000);
      // ... and not a blank frame: a uniform 640px JPEG is a couple of KB.
      expect(bytes.length).toBeGreaterThan(5_000);
      images.push(bytes);
      await testInfo.attach(`snapshot-${id.slice(0, 1)}`, {
        body: bytes,
        contentType: 'image/jpeg',
      });
    }
    expect(
      images[0].equals(images[1]),
      'the second snapshot must show the changed view',
    ).toBe(false);
  });
});
