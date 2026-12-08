import { test, expect, type Locator } from '@playwright/test';
import {
  cleanupWorkspace,
  EnterWorkspaceError,
  latestAssistantMessageId,
  mapCanvasPresent,
  mapRendered,
  messagesAreMonotonic,
  openChatInput,
  openWorkspace,
  snapshotMessageCount,
  viewportIds,
  viewportNameMatches,
  viewportsPresent,
  waitForAssistantAnswer,
} from './_invariants';
import * as narrate from './_narrate';

/**
 * UX regression flow: the agent fetches live geospatial data and opens it on
 * the map without inventing a dataset id.
 *
 * This was disabled under #582 while dynamic data sources were not
 * introspectable from the sandbox SDK. The agent now discovers the seismic
 * source through data.sources and controls the UI through ui.show(handle), so
 * the exact WorkspaceObject id crosses the sandbox boundary mechanically.
 *
 * The flow guards that contract deterministically: a real, non-empty dataset
 * layer must reach validated map state, and no fabricated dataset id may reach
 * the browser. Screenshots are attached for diagnosis only.
 */

const QUESTION = 'Show me recent earthquakes on the map.';
const FOLLOW_UP = 'Which of those was the strongest?';

async function mapLayerCount(map: Locator): Promise<number> {
  const toggle = map.getByRole('button', { name: /^Layers \(\d+\)$/ }).first();
  if ((await toggle.count()) === 0) return 0;
  const match = (await toggle.textContent())?.match(/Layers \((\d+)\)/);
  return match ? Number(match[1]) : 0;
}

async function renderedMapLayerCount(map: Locator): Promise<number> {
  const value = await map
    .locator('[data-map-rendered-layer-count]')
    .first()
    .getAttribute('data-map-rendered-layer-count');
  return Number(value ?? 0);
}

test.describe('Flow: agent opens the map', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('answers a geospatial question and plots it on the map, keeping state coherent', async ({
    page,
  }, testInfo) => {
    test.setTimeout(420_000);

    narrate.describeFlow(
      'Agent opens the map',
      'Open a workspace (default analyst preset: chat + map)',
      'Start a new chat (fresh viewport shows the conversation list first)',
      `Ask: "${QUESTION}"`,
      'Confirm a validated, non-empty dataset layer rendered on the map',
      `Follow up: "${FOLLOW_UP}" and confirm state stays coherent`,
    );

    const consoleErrors: string[] = [];
    const failedRequests: string[] = [];
    page.on('console', (message) => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    page.on('pageerror', (error) =>
      consoleErrors.push(`PAGE ERROR: ${error.message}`),
    );
    page.on('response', (response) => {
      if (response.status() >= 400) {
        failedRequests.push(`${response.status()} ${response.url()}`);
      }
    });

    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // --- Step 1: open an isolated workspace and start a chat -----------------
    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (error) {
      if (error instanceof EnterWorkspaceError) {
        createdWorkspaceId = error.workspaceId;
      }
      throw error;
    }

    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 45_000 });
    await page.waitForSelector('[data-viewport-id="map"]', { timeout: 45_000 });
    await viewportsPresent(page, ['chat', 'map']);
    await viewportNameMatches(page, 'chat', 'chat');
    await viewportNameMatches(page, 'map', 'map');

    const baselineViewports = await viewportIds(page);
    const chat = page.locator('[data-viewport-id="chat"]');
    const map = page.locator('[data-viewport-id="map"]');
    const input = await openChatInput(page, 'chat');
    const layersBeforeAsk = await mapLayerCount(map);
    const renderedLayersBeforeAsk = await renderedMapLayerCount(map);

    // --- Step 2: ask the agent to fetch and show live seismic data -----------
    const messagesBeforeAsk = await snapshotMessageCount(chat);
    const assistantBeforeAsk = await latestAssistantMessageId(page);
    await input.fill(QUESTION);
    await input.press('Enter');

    await expect
      .poll(async () => chat.locator('[data-message-id]').count(), {
        timeout: 120_000,
        message: 'agent never produced a message',
      })
      .toBeGreaterThan(messagesBeforeAsk);

    const messagesAfterAsk = await messagesAreMonotonic(chat, messagesBeforeAsk);
    const answer = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: assistantBeforeAsk,
    });
    await mapRendered(page, 'map');

    // A canvas proves only that deck.gl initialized. A non-zero Layers control
    // proves an accepted dataset id actually reached map state, and the
    // rendered-layer count proves that layer drew something. Together they
    // catch the "agent says plotted, map is empty" regression.
    await expect
      .poll(() => mapLayerCount(map), {
        timeout: 120_000,
        message: 'agent claimed a map result but no validated dataset layer was added',
      })
      .toBeGreaterThan(layersBeforeAsk);
    await expect(
      page.getByText('Map action skipped', { exact: true }),
      'the agent emitted an invalid or non-spatial dataset id',
    ).toHaveCount(0);
    await expect
      .poll(() => renderedMapLayerCount(map), {
        timeout: 120_000,
        message:
          'validated map state never rendered a non-empty dataset layer',
      })
      .toBeGreaterThan(renderedLayersBeforeAsk);

    const mapCanvasUp = await mapCanvasPresent(page, 'map');
    const mapShot = await map.screenshot();
    const pageShot = await page.screenshot({ fullPage: true });
    await testInfo.attach('map-after-answer', {
      body: mapShot,
      contentType: 'image/png',
    });
    await testInfo.attach('page-after-answer', {
      body: pageShot,
      contentType: 'image/png',
    });
    await testInfo.attach('agent-answer-turn-1', {
      body: answer || '(empty)',
      contentType: 'text/plain',
    });

    narrate.turn(1, QUESTION, answer);
    narrate.observed({
      mapCanvasPresent: mapCanvasUp,
      mapLayersBefore: layersBeforeAsk,
      mapLayersAfter: await mapLayerCount(map),
      renderedMapLayersAfter: await renderedMapLayerCount(map),
    });

    // --- Step 3: follow-up preserves the original state ----------------------
    const assistantBeforeFollowUp = await latestAssistantMessageId(page);
    await input.fill(FOLLOW_UP);
    await input.press('Enter');

    await expect
      .poll(async () => chat.locator('[data-message-id]').count(), {
        timeout: 120_000,
        message: 'follow-up produced no new message',
      })
      .toBeGreaterThan(messagesAfterAsk);

    narrate.turn(
      2,
      FOLLOW_UP,
      await waitForAssistantAnswer(page, {
        afterAssistantMessageId: assistantBeforeFollowUp,
      }),
    );
    await messagesAreMonotonic(chat, messagesAfterAsk);
    await viewportsPresent(page, baselineViewports);

    // A fabricated id emitted to the browser produces a failed authoritative
    // metadata lookup. Preserve the full diagnostics, and fail explicitly when
    // that regression signal appears.
    const failedDatasetLookups = failedRequests.filter(
      (request) => /\/xylem\/api\/v1\/datasets\/[^/?\s]+(?:\?|$)/.test(request),
    );
    expect(
      failedDatasetLookups,
      `invalid dataset ids reached the browser: ${failedDatasetLookups.join(', ')}`,
    ).toEqual([]);

    await testInfo.attach('diagnostics', {
      body: JSON.stringify({ consoleErrors, failedRequests }, null, 2),
      contentType: 'application/json',
    });
  });
});
