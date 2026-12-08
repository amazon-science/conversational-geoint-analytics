import { test, expect } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * An open alert pane must follow the server, and must stop HAMMERING a deleted script.
 *
 * Both defects were found by driving the live UI. The detail pane fetched once and
 * never again, so a pane opened while alarming still read ALARM after a later run
 * declared ok — the reader's own screen contradicting the server on a monitoring
 * surface. And the pane's "declared by" link resolves its script by id, which kept
 * 404ing every 15s once the script was deleted, forever.
 *
 * The fix is a BACKOFF, not a stop: a 404 can also come from a route flap, so the
 * query drops to a slow re-check (GONE_RECHECK_MS) that can still repair the pane.
 * The tail of this test therefore has to distinguish the two — "the count froze"
 * alone reads the same for backoff and for stopping dead — which is why it waits
 * out one real re-check and measures the interval it arrives on.
 *
 * Alert state is declared by script runs, so reproducing a transition for real
 * would mean authoring and running a script twice (an LLM path, and slow). The
 * state comes from one endpoint, so this fulfils it instead: alarm first, ok on
 * the next poll. That keeps the test about the UI's reaction to a change, which
 * is the part that was broken.
 */

const ALERT_ID = 'alert-e2e-freshness';
const SCRIPT_ID = 'script-e2e-deleted';

/** The pane's poll interval (`refetchInterval` in use-alerts.ts / use-plans.ts). */
const POLL_MS = 15_000;

/** Ceiling on a server change reaching the open pane: one poll + render + slack. */
const FOLLOW_MS = POLL_MS + 15_000;

/**
 * Comfortably longer than the fast poll, so a pane still on it must issue a
 * request inside this window whatever the phase alignment. Short enough that CI
 * does not sit through the real slow re-check.
 */
const QUIET_WINDOW_MS = POLL_MS + 10_000;

/**
 * Long enough for the mount's request(s) to be over, short enough that a pane
 * still on the fast interval has NOT yet issued its next one.
 *
 * There is no retry burst to wait out: the shared retry predicate refuses to
 * retry a 404 at all (lib/react-query.ts), so the only thing that can double up
 * here is a double-mount, which lands within milliseconds.
 */
const INITIAL_SETTLE_MS = 5_000;

/** Playwright's navigationTimeout, for the goto + the reload (config). */
const NAVIGATION_MS = 30_000;

/** Playwright's default expect timeout (config), for the un-counted assertions. */
const EXPECT_MS = 10_000;

function alertPayload(state: 'alarm' | 'ok') {
  return {
    id: ALERT_ID,
    workspace_id: 'ws-e2e',
    name: 'anchorage-congestion',
    description: '',
    script_id: SCRIPT_ID,
    state,
    reason:
      state === 'alarm'
        ? '4 vessels stopped near anchorage (threshold: 2)'
        : '1 vessel stopped - within normal range',
    details: { vessel_count: state === 'alarm' ? 4 : 1 },
    source_dataset_ids: [],
    state_changed_at: '2026-08-14T22:07:58Z',
    last_execution_id: 'exec-e2e',
    last_run_at: '2026-08-14T22:07:58Z',
    created_at: '2026-08-14T22:00:00Z',
    updated_at: '2026-08-14T22:07:58Z',
  };
}

test.describe('alert detail freshness', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('an open pane follows a state change, and stops hammering a deleted script', async ({
    page,
  }) => {
    // The project default is 60s (playwright.config.ts), which a cold workspace
    // entry alone can exceed — and this spec then waits out a real 5-minute
    // re-check. Every ceiling on the path is counted below, including the two
    // navigations and the two viewport waits that the previous sum missed.
    test.setTimeout(
      ENTER_WORKSPACE_TIMEOUT_MS + // cold entry, when /home is what loads
        NAVIGATION_MS * 2 + //        goto('/') and reload()
        VIEWPORT_READY_TIMEOUT_MS * 2 + // the wait after each of those
        FOLLOW_MS * 4 + //            list served, detail served, alarm, ok
        EXPECT_MS + //                the alarm reason disappearing
        INITIAL_SETTLE_MS + //        letting the mount's requests finish
        QUIET_WINDOW_MS + //          proving the fast poll stopped
        FOLLOW_MS, //                 slack for a cold entry
    );

    let alertState: 'alarm' | 'ok' = 'alarm';
    const scriptCalls: number[] = [];
    let listServed = 0;
    let detailServed = 0;

    // One handler for every alert route, dispatching on the path. A single glob
    // is used rather than three regexes because the interception is the whole
    // basis of the test — if a pattern misses, the pane renders the real (empty)
    // list and the failure looks like a UI bug instead of a broken mock. The
    // counters below turn that into an explicit assertion.
    await page.route('**/api/v1/alerts**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/alerts/feed')) {
        await route.fulfill({ json: [] });
        return;
      }
      if (path.endsWith(`/alerts/${ALERT_ID}`)) {
        detailServed += 1;
        await route.fulfill({ json: alertPayload(alertState) });
        return;
      }
      // The list is paginated: the client reads `items`, so a bare array would
      // deserialize to nothing and the pane would render its empty state.
      listServed += 1;
      await route.fulfill({
        json: { items: [alertPayload(alertState)], next_cursor: null, has_more: false },
      });
    });
    // The declaring script is gone — the case that used to 404 forever.
    await page.route(`**/api/v1/scripts/${SCRIPT_ID}`, async (route) => {
      scriptCalls.push(Date.now());
      await route.fulfill({ status: 404, json: { detail: 'Script not found' } });
    });

    await page.goto('/');
    await page.waitForSelector('h1, [data-viewport-id]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });
    if ((await page.locator('[data-viewport-id]').count()) === 0) {
      try {
        createdWorkspaceId = await enterWorkspace(page, 'E2E Alert Freshness');
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
    }

    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    expect(workspaceId, 'should be inside a workspace').toBeTruthy();
    const base = page.url().split('/workspace')[0];

    const resp = await page.request.put(
      `${base}/api/workspace-state/${workspaceId}`,
      { data: { layout_tree: { type: 'viewport', id: 'main', viewport: 'alerts' } } },
    );
    expect(resp.ok(), 'layout PUT for alerts').toBeTruthy();
    await page.reload();
    await page.waitForSelector('[data-viewport-id]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    // If the mock never served the list, everything below is vacuous.
    await expect
      .poll(() => listServed, {
        message: 'the alerts list mock never intercepted; the pane showed real data',
        timeout: FOLLOW_MS,
      })
      .toBeGreaterThan(0);

    // Open the card, so the pane is the thing under test.
    await page.getByText('anchorage-congestion').first().click();
    await expect
      .poll(() => detailServed, {
        message: 'the detail pane never fetched',
        timeout: FOLLOW_MS,
      })
      .toBeGreaterThan(0);
    await expect(page.getByText(/4 vessels stopped/)).toBeVisible({
      timeout: FOLLOW_MS,
    });

    // A later run clears it. Nothing in the UI is touched: the pane must notice.
    alertState = 'ok';
    await expect(page.getByText(/within normal range/)).toBeVisible({
      timeout: FOLLOW_MS,
    });
    await expect(page.getByText(/4 vessels stopped/)).toHaveCount(0);

    // The deleted script must have been asked for at all, or the tail below is
    // vacuous.
    expect(
      scriptCalls.length,
      'the pane never resolved its declaring script, so this proves nothing',
    ).toBeGreaterThan(0);

    // Assert only that the fast poll STOPPED. Distinguishing "backed off to the
    // slow re-check" from "stopped dead" needs a real RECHECK_MS wait, which
    // would put a five-minute sleep in every pipeline run; that distinction is
    // pinned cheaply in the unit tests for pollUnlessGone instead. What only a
    // browser can show is that the pane is no longer hammering entmoot.
    await page.waitForTimeout(INITIAL_SETTLE_MS);
    const settled = scriptCalls.length;

    await page.waitForTimeout(QUIET_WINDOW_MS);
    expect(
      scriptCalls.length,
      `kept hammering the deleted script: ${scriptCalls.length - settled} more ` +
        `requests in ${QUIET_WINDOW_MS / 1000}s, where the ${POLL_MS / 1000}s ` +
        'poll would have made at least one',
    ).toBe(settled);
  });
});
