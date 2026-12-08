import { test, expect } from '@playwright/test';
import { openChatInput, openWorkspace } from './flows/_invariants';
import { mockExecution, bracketEvents } from './_mock-execution';

/**
 * E2E coverage for #529 — how the browser treats agent-requested map actions.
 *
 * Xylem's `UIAction` tool owns validation, and the sandbox SDK emits a
 * `ui_action` event only for the actions it accepted. Those events carry
 * `validated: true` (the wire default) and the browser applies them without
 * re-checking — re-deciding against the client capability cache, which lags
 * ~10s behind ListWorkspaceObjects, vetoed correct actions on datasets the
 * agent had just created.
 *
 * The browser guard therefore exists for exactly one case: an event that did
 * NOT go through the tool, flagged `validated: false` (the chat executor's
 * auto-surface net). This spec covers all three resulting behaviours:
 *   - unvalidated + non-spatial → warning toast, map state untouched;
 *   - unvalidated + spatial     → applies (proves the guard rejects rather
 *     than dropping ALL actions);
 *   - validated + unlisted id   → applies with NO toast. This is the bug that
 *     prompted the change: a dataset created mid-turn is absent from the
 *     client's workspace listing, and the browser used to read that absence
 *     as "does not exist" and drop the action.
 *
 * The agent's event stream is scripted via the mock-execution harness (the
 * chat session, store pipeline, and UI are real; only Bedrock is bypassed),
 * and the dataset metadata lookup is mocked at the Xylem HTTP boundary —
 * exactly the query `applyValidatedUIAction` performs for unvalidated actions.
 */

const NONSPATIAL_ID = 'e2e-nonspatial-dataset';
const SPATIAL_ID = 'e2e-spatial-dataset';
/** Stands in for a dataset created mid-turn: absent from any workspace listing. */
const FRESH_ID = 'e2e-fresh-unlisted-dataset';

function datasetBody(id: string, spatial: boolean) {
  return JSON.stringify({
    id,
    title: spatial ? 'Spatial E2E Object' : 'Tabular E2E Object',
    source: 'e2e',
    structure: 'structured',
    dimensions: spatial
      ? { spatial: { geometry_type: 'point' } }
      : {},
    current_count: 1,
  });
}

/** The map's layers toggle renders only when a map has at least one layer. */
function layersToggle(page: import('@playwright/test').Page) {
  return page.locator('button', { hasText: /^Layers \(\d+\)$/ });
}

test.describe('Non-spatial map action guard (#529)', () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
  });

  test('unvalidated non-spatial dataset warns and leaves map state unchanged', async ({
    page,
  }) => {
    await page.route(`**/xylem/api/v1/datasets/${NONSPATIAL_ID}`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: datasetBody(NONSPATIAL_ID, false),
      }),
    );

    await mockExecution(page, {
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          { type: 'content', content: 'Putting that dataset on the map.' },
          {
            type: 'ui_action',
            action: 'set_active_dataset',
            params: { dataset_id: NONSPATIAL_ID },
            // Bypassed the UIAction tool (the auto-surface net's shape), so
            // nothing server-side checked this dataset — the browser must.
            validated: false,
          },
        ]),
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const layersBefore = await layersToggle(page).count();

    const input = await openChatInput(page, 'chat');
    await input.fill('Show the tabular dataset on the map');
    await input.press('Enter');

    // The rejection surfaces as a user-visible warning toast. (.first():
    // Radix mirrors the toast into an aria-live announcer node, so the text
    // matches twice — the toast itself and its screen-reader echo.)
    await expect(
      page.getByText('Map action skipped', { exact: true }).first(),
      'non-spatial map action must produce a warning toast',
    ).toBeVisible({ timeout: 30_000 });
    await expect(
      page.getByText(/has no spatial data, so the map was not changed/).first(),
    ).toBeVisible();

    // And the map was NOT mutated: no layer appeared on any map viewport.
    expect(await layersToggle(page).count()).toBe(layersBefore);
  });

  test('unvalidated spatial dataset control: the same action applies a map layer', async ({
    page,
  }) => {
    await page.route(`**/xylem/api/v1/datasets/${SPATIAL_ID}`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: datasetBody(SPATIAL_ID, true),
      }),
    );
    // The new layer immediately fetches its data; keep it inert but valid.
    await page.route(`**/xylem/api/v1/datasets/${SPATIAL_ID}/data*`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dataset_id: SPATIAL_ID,
          workspace_id: 'e2e',
          structure: 'structured',
          is_spatial: true,
          data: { type: 'FeatureCollection', features: [] },
          metadata: { source: 'e2e', title: 'Spatial E2E Object', description: null },
        }),
      }),
    );

    await mockExecution(page, {
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          { type: 'content', content: 'Adding the spatial dataset.' },
          {
            type: 'ui_action',
            action: 'set_active_dataset',
            params: { dataset_id: SPATIAL_ID },
            validated: false,
          },
        ]),
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill('Show the spatial dataset on the map');
    await input.press('Enter');

    // Applied: a map viewport now carries the layer (toggle shows a count).
    await expect(
      layersToggle(page).first(),
      'spatial dataset should be applied as a map layer',
    ).toBeVisible({ timeout: 30_000 });

    // And no warning toast fired for the valid action.
    await expect(page.getByText('Map action skipped', { exact: true })).toHaveCount(0);
  });

  test('a Xylem-validated action is applied without a client-side veto', async ({
    page,
  }) => {
    // The regression this guards: the browser used to re-validate every map
    // action against its own lagging view and drop it on disagreement — which
    // is exactly what broke datasets the agent had just created. A validated
    // action must be applied, with no "skipped" toast.
    //
    // Uses a FRESH id that no workspace listing can contain, reproducing the
    // real failure: unknown to the client, already approved by Xylem. Note
    // this also means `isKnownNonSpatial` (the surviving permissive guard in
    // viewport-slice) cannot fire, since it needs a positive cache hit.
    await page.route(`**/xylem/api/v1/datasets/${FRESH_ID}`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: datasetBody(FRESH_ID, true),
      }),
    );
    await page.route(`**/xylem/api/v1/datasets/${FRESH_ID}/data*`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dataset_id: FRESH_ID,
          workspace_id: 'e2e',
          structure: 'structured',
          is_spatial: true,
          data: { type: 'FeatureCollection', features: [] },
          metadata: { source: 'e2e', title: 'Fresh E2E Object', description: null },
        }),
      }),
    );

    await mockExecution(page, {
      buildEvents: (ctx) =>
        bracketEvents(ctx, [
          { type: 'content', content: 'Putting that dataset on the map.' },
          {
            type: 'ui_action',
            action: 'set_active_dataset',
            params: { dataset_id: FRESH_ID },
            // Xylem validated and accepted this action (the SDK path). A
            // server that omits the field is treated the same way.
            validated: true,
          },
        ]),
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill('Show the fresh dataset on the map');
    await input.press('Enter');

    // Applied, and the user is never told the action was skipped. Before the
    // fix this was dropped with "was not found in the workspace".
    await expect(
      layersToggle(page).first(),
      'a Xylem-validated action must be applied by the browser',
    ).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText('Map action skipped', { exact: true })).toHaveCount(0);
  });
});
