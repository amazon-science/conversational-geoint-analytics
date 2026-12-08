import { test, expect } from '@playwright/test';
import {
  openWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  viewportIds,
} from './flows/_invariants';

/**
 * Layout determinism — the fix for the 4-pane vs 1-pane lottery.
 *
 * The reported bug: opening a workspace sometimes showed the nice 4-pane
 * analysis preset and sometimes one giant chat pane, unpredictably. Root
 * cause was a save-during-load race: the layout save subscription was live
 * while the persisted layout loaded asynchronously, so any mutation in that
 * window persisted the provisional single-chat default under the workspace's
 * key — permanently poisoning it ("layout poisoning").
 *
 * The fix gates rendering AND saving on hydration (layoutHydrated). This
 * spec hammers the load path: repeated hard reloads of the same workspace
 * must always converge to the SAME layout. One divergent run reproduces the
 * bug class.
 */

const RELOAD_ROUNDS = 5;

test.describe('Workspace layout is deterministic across reloads', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted (shared-cluster hygiene, #587/#638).
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('repeated reloads always restore the same viewport set', async ({
    page,
  }, testInfo) => {
    test.setTimeout(240_000);

    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    await page.waitForSelector('[data-viewport-id]', { timeout: 30000 });

    // Let hydration + any first-save debounce settle before baselining.
    await page.waitForTimeout(1500);
    const baseline = (await viewportIds(page)).sort();
    expect(baseline.length, 'workspace should render at least one viewport').toBeGreaterThan(0);

    const runs: string[][] = [baseline];
    for (let i = 0; i < RELOAD_ROUNDS; i++) {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForSelector('[data-viewport-id]', { timeout: 30000 });
      await page.waitForTimeout(1500);
      const ids = (await viewportIds(page)).sort();
      runs.push(ids);
      expect(
        ids,
        `reload ${i + 1}: viewport set diverged from baseline — the layout lottery is back`,
      ).toEqual(baseline);
    }

    await testInfo.attach('layout-runs', {
      body: JSON.stringify({ baseline, runs }, null, 2),
      contentType: 'application/json',
    });
  });
});
