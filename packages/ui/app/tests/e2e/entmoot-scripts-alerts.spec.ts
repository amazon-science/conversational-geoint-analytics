import { test, expect } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
} from './flows/_invariants';

/**
 * The UI reads scripts and alerts from ENTMOOT, not xylem.
 *
 * This MR moved both tables into entmoot and cut the client over: the script and
 * alert methods left `XylemClient` for `EntmootClient`, and the four write verbs
 * became plain REST instead of `gateway.invokeTool` against roots-aspen (which
 * meant scraping execution ids out of tool-result *text*).
 *
 * Unit tests cover the client in isolation with a mocked ServiceClient, so they
 * cannot catch the thing most likely to break on a real deploy: the viewport
 * calling a path nothing serves any more. xylem no longer serves `/scripts` or
 * `/alerts` at all, so a missed call site is a 404 — which the viewport would
 * render as an empty list rather than an error.
 *
 * So this asserts on the NETWORK, not just on pixels: every script/alert request
 * the app makes must go to `/entmoot/...` and come back non-404.
 */

const SCRIPTS_OR_ALERTS = /\/(scripts|alerts)(\/|\?|$)/;

test.describe('scripts and alerts are served by entmoot', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('the plan and alerts viewports load from entmoot with no 404s', async ({
    page,
  }) => {
    const calls: { url: string; status: number }[] = [];
    page.on('response', (r) => {
      const u = new URL(r.url()).pathname;
      if (SCRIPTS_OR_ALERTS.test(u)) calls.push({ url: u, status: r.status() });
    });

    await page.goto('/');
    await page.waitForSelector('h1, [data-viewport-id]', { timeout: 30000 });

    if ((await page.locator('[data-viewport-id]').count()) === 0) {
      try {
        createdWorkspaceId = await enterWorkspace(page, 'E2E Entmoot Scripts');
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
    }

    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    expect(workspaceId, 'should be inside a workspace').toBeTruthy();
    const base = page.url().split('/workspace')[0];

    // Drive both viewports this MR touched, through the layout API rather than
    // the header dropdown — the dropdown is chrome, the data path is the point.
    for (const viewport of ['plan', 'alerts'] as const) {
      const resp = await page.request.put(
        `${base}/api/workspace-state/${workspaceId}`,
        { data: { layout_tree: { type: 'viewport', id: 'main', viewport } } },
      );
      expect(resp.ok(), `layout PUT for ${viewport}`).toBeTruthy();
      await page.reload();
      await page.waitForSelector('[data-viewport-id]', { timeout: 45000 });
      // Give the viewport's fetches time to land before asserting on them.
      await page.waitForTimeout(3000);
      await page.screenshot({
        path: `playwright-report/entmoot-${viewport}-viewport.png`,
        fullPage: true,
      });
    }

    // The viewports must actually have talked to a script/alert endpoint —
    // otherwise the assertions below pass vacuously.
    expect(
      calls.length,
      'no /scripts or /alerts requests observed; the viewports never fetched',
    ).toBeGreaterThan(0);

    // Every one of them goes to entmoot. A leftover xylem call is the regression.
    const notEntmoot = calls.filter((c) => !c.url.includes('/entmoot/'));
    expect(
      notEntmoot,
      `script/alert calls not routed to entmoot: ${JSON.stringify(notEntmoot)}`,
    ).toEqual([]);

    // And none 404 — xylem's routes are gone, so a stale path fails this way.
    const missing = calls.filter((c) => c.status === 404);
    expect(
      missing,
      `script/alert endpoints returning 404: ${JSON.stringify(missing)}`,
    ).toEqual([]);

    // Nothing 5xx either: the stores are new, so a bad DSN/schema shows up here.
    const broken = calls.filter((c) => c.status >= 500);
    expect(
      broken,
      `script/alert endpoints returning 5xx: ${JSON.stringify(broken)}`,
    ).toEqual([]);
  });
});
