import { test, expect, type Page, type Route } from '@playwright/test';
import {
  ENTER_WORKSPACE_TIMEOUT_MS,
  EnterWorkspaceError,
  cleanupWorkspace,
  enterWorkspace,
  openChatInput,
  waitForAssistantResponseComplete,
} from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * A first chat turn in a new workspace writes a spatial dataset and a
 * non-spatial aggregate, and its only UI action (the auto-surface net's
 * unvalidated `set_active_dataset` for the aggregate) is refused by the map.
 * Both objects must still appear in Explorer, without a reload and before the
 * 30 s head poll could have found them.
 *
 * The turn's events are scripted with the mock-execution harness (chat
 * session, store pipeline and UI are real). Its writes are modelled at the
 * Xylem boundary: the listing is empty until the stream is served, then
 * returns the two objects.
 */

const POINTS_ID = 'e2e-first-turn-points';
const AGGREGATE_ID = 'e2e-first-turn-aggregate';
const POINTS_TITLE = 'E2E first-turn earthquake points';
const AGGREGATE_TITLE = 'E2E first-turn magnitude tiers';

/**
 * Well under the 30 s settled head poll, so the turn ending is what normally
 * refreshes the list. (A poll tick that lands inside the window also passes.)
 */
const REFRESH_BUDGET_MS = 10_000;

function workspaceObject(id: string, title: string, spatial: boolean) {
  return {
    id,
    title,
    source: 'e2e',
    structure: 'structured',
    status: 'complete',
    current_count: 3,
    created_at: new Date().toISOString(),
    parent_dataset_ids: [],
    dimensions: {
      tabular: { columns: [{ name: 'mag', type: 'double' }], identity_column: null },
      spatial: spatial ? { geometry_type: 'point' } : null,
    },
  };
}

/** True for the paged object listing only, not search or one object by id. */
function isObjectListing(url: URL): boolean {
  return url.pathname.endsWith('/xylem/api/v1/datasets');
}

async function routeObjectListing(page: Page, turnWrote: () => boolean) {
  await page.route(isObjectListing, (route: Route) => {
    if (!turnWrote()) return route.continue();
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        // Newest first, as Xylem orders them.
        items: [
          workspaceObject(AGGREGATE_ID, AGGREGATE_TITLE, false),
          workspaceObject(POINTS_ID, POINTS_TITLE, true),
        ],
        has_more: false,
        next_cursor: null,
      }),
    });
  });
  // The auto-surface net's metadata lookup for the aggregate it picked.
  await page.route(`**/xylem/api/v1/datasets/${AGGREGATE_ID}`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(workspaceObject(AGGREGATE_ID, AGGREGATE_TITLE, false)),
    }),
  );
}

test.describe('First chat turn in a new workspace', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS + 60_000 });

  let workspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('Explorer lists the datasets the turn created, without a reload', async ({
    page,
  }) => {
    let turnWrote = false;
    await routeObjectListing(page, () => turnWrote);
    await mockExecution(page, {
      buildEvents: (ctx) => {
        // The stream is served once the turn has run: its objects exist now.
        turnWrote = true;
        return bracketEvents(ctx, [
          {
            type: 'content',
            content: 'Found the earthquakes and summarised them by magnitude.',
          },
          {
            type: 'ui_action',
            action: 'set_active_dataset',
            params: { dataset_id: AGGREGATE_ID },
            validated: false,
          },
        ]);
      },
    });

    try {
      workspaceId = await enterWorkspace(page, 'First Turn Datasets');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }

    await page.getByRole('button', { name: 'Layout' }).click();
    await page.getByRole('menuitem', { name: 'Analysis' }).click();
    const explorer = page.locator('[data-viewport-id="explorer"]');
    await expect(
      explorer.getByText('No objects in this workspace'),
      'a brand-new workspace starts empty',
    ).toBeVisible({ timeout: 30_000 });

    const input = await openChatInput(page, 'chat');
    await input.fill('Find earthquakes of magnitude 4.5 or greater in the last 7 days');
    await input.press('Enter');
    await waitForAssistantResponseComplete(page, { timeoutMs: 30_000 });

    // Both objects the turn wrote are listed, the spatial one included, though
    // the only UI action of the turn was refused by the map.
    await expect(explorer.getByText(POINTS_TITLE)).toBeVisible({
      timeout: REFRESH_BUDGET_MS,
    });
    await expect(explorer.getByText(AGGREGATE_TITLE)).toBeVisible();
    await expect(explorer.getByText('No objects in this workspace')).toHaveCount(0);
  });
});
