import { test, expect, type Locator } from '@playwright/test';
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
 * Flow: the agent declutters the map — it hides the layer left over
 * from the previous question and highlights its answer layer.
 *
 * Turn 1 builds two point layers (context + answer) and shows both. Turn 2
 * asks the agent to make the answer stand out. Asserted from the Layers
 * panel, which reflects the map's persisted MapViewportStateV1: some layer
 * ends hidden (not removed), the visible layer carries its own color, and the
 * map draws fewer dataset layers than before. Then a reload proves the
 * settings persisted with the workspace layout. The agent's wording, layer
 * names and exact color vary per run — only the outcome is asserted.
 */

const BUILD = [
  'Using analytics.sql with ST_Point, create two small point datasets near',
  'San Francisco (around lon -122.42, lat 37.77): "Normal traffic" with 30',
  'random points, and "Anomalous tracks" with 5 points. Show both on the map.',
].join(' ');
const HIGHLIGHT =
  'Highlight the anomalous tracks in red and hide the normal traffic layer.';

interface LayerRowState {
  visible: boolean;
  color: string;
}

async function openLayersPanel(map: Locator): Promise<void> {
  if ((await map.locator('[data-map-layers-panel]').count()) > 0) return;
  await map.getByRole('button', { name: /^Layers \(\d+\)$/ }).first().click();
  await expect(map.locator('[data-map-layers-panel]')).toBeVisible();
}

async function layerRows(map: Locator): Promise<LayerRowState[]> {
  return map.locator('[data-map-layer-row]').evaluateAll((rows) =>
    rows.map((row) => ({
      visible: row.getAttribute('data-layer-visible') === 'true',
      color: row.getAttribute('data-layer-color') ?? '',
    })),
  );
}

async function renderedLayerCount(map: Locator): Promise<number> {
  const value = await map
    .locator('[data-map-rendered-layer-count]')
    .first()
    .getAttribute('data-map-rendered-layer-count');
  return Number(value ?? 0);
}

/** Some layer hidden, and some visible layer drawn in its own color. */
function isHighlighted(rows: LayerRowState[]): boolean {
  return rows.some((r) => !r.visible) && rows.some((r) => r.visible && r.color !== '');
}

test.describe('Flow: agent highlights the answer layer', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('hides the context layer and colors the answer, and it persists', async ({
    page,
  }, testInfo) => {
    test.setTimeout(480_000);

    narrate.describeFlow(
      'Agent highlights the answer layer',
      'Open a workspace (chat + map) and start a chat',
      'Ask the agent to build and show two point layers',
      `Ask: "${HIGHLIGHT}"`,
      'Confirm a layer is hidden (still listed) and the visible one has its own color',
      'Reload and confirm the layer settings persisted',
    );

    const consoleErrors: string[] = [];
    page.on('pageerror', (error) => consoleErrors.push(`PAGE ERROR: ${error.message}`));

    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (error) {
      if (error instanceof EnterWorkspaceError) createdWorkspaceId = error.workspaceId;
      throw error;
    }
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 45_000 });
    await page.waitForSelector('[data-viewport-id="map"]', { timeout: 45_000 });
    await viewportsPresent(page, ['chat', 'map']);
    const map = page.locator('[data-viewport-id="map"]');
    const input = await openChatInput(page, 'chat');

    // --- Turn 1: two layers on the map ---------------------------------------
    const beforeBuild = await latestAssistantMessageId(page);
    await input.fill(BUILD);
    await input.press('Enter');
    const built = await waitForAssistantAnswer(page, { afterAssistantMessageId: beforeBuild });
    narrate.turn(1, BUILD, built);
    await mapRendered(page, 'map');
    await expect
      .poll(() => renderedLayerCount(map), {
        timeout: 120_000,
        message: 'the agent never drew both point layers',
      })
      .toBeGreaterThanOrEqual(2);
    const renderedBefore = await renderedLayerCount(map);
    await openLayersPanel(map);
    const rowsBefore = await layerRows(map);
    expect(rowsBefore.every((r) => r.visible), 'a fresh layer started hidden').toBe(true);

    // --- Turn 2: highlight the answer, hide the context ----------------------
    const beforeHighlight = await latestAssistantMessageId(page);
    await input.fill(HIGHLIGHT);
    await input.press('Enter');
    const highlighted = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: beforeHighlight,
    });
    narrate.turn(2, HIGHLIGHT, highlighted);

    await openLayersPanel(map);
    await expect
      .poll(async () => isHighlighted(await layerRows(map)), {
        timeout: 60_000,
        message: 'no layer was hidden while another kept its own color',
      })
      .toBe(true);
    const rowsAfter = await layerRows(map);
    // Hidden, not removed: the context layer is still one click away.
    expect(rowsAfter.length).toBeGreaterThanOrEqual(2);
    await expect
      .poll(() => renderedLayerCount(map), {
        timeout: 30_000,
        message: 'the hidden layer is still drawn',
      })
      .toBeLessThan(renderedBefore);

    await testInfo.attach('map-after-highlight', {
      body: await map.screenshot(),
      contentType: 'image/png',
    });

    // --- Reload: the settings persisted with the workspace layout ------------
    await page.reload();
    await page.waitForSelector('[data-viewport-id="map"]', { timeout: 60_000 });
    const reloadedMap = page.locator('[data-viewport-id="map"]');
    await openLayersPanel(reloadedMap);
    await expect
      .poll(async () => isHighlighted(await layerRows(reloadedMap)), {
        timeout: 60_000,
        message: 'hidden/color settings were lost on reload',
      })
      .toBe(true);

    narrate.observed({ rowsBefore, rowsAfter, renderedBefore });
    expect(consoleErrors).toEqual([]);
  });
});
