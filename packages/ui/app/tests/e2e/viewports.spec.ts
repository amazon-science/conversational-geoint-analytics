import { test, expect } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  VIEWPORT_READY_TIMEOUT_MS,
  waitForAppShell,
} from './flows/_invariants';

/**
 * Viewport interaction tests — validates the core viewport system works
 * after authentication: switching types, splitting, maximizing, closing.
 *
 * Each test is self-contained and works regardless of the starting layout.
 */

test.describe('Viewport interactions', () => {
  // Cold entry + the diagnostics/layout-reset reload in beforeEach can exceed
  // the 60s project default; budget one entry plus one more viewport wait.
  // Degraded entries are recovered by the project's `retries: 2`.
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS,
  });

  let createdWorkspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    // Clear stale JWE session_data cookie — forces Better Auth to validate
    // the session token against the DB instead of using cached (possibly
    // stale) JWE data from a previous response. Critical for multi-replica
    // deployments where each replica may have different in-memory state.
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // Capture console errors and failed network requests
    const consoleErrors: string[] = [];
    const failedRequests: string[] = [];
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => consoleErrors.push(`PAGE ERROR: ${err.message}`));
    page.on('response', (resp) => {
      if (resp.status() >= 400) {
        failedRequests.push(`${resp.status()} ${resp.url()}`);
      }
    });

    // Capture response headers from the navigation
    const [response] = await Promise.all([
      page.waitForEvent('response', (r) => r.url().includes('/home') || r.url() === page.url()),
      page.goto('/'),
    ]).catch(() => [null]);

    // Wait for page to render (30s — first load may auto-provision workspace)
    // Throws at once if the browser lands on the IdP (the shared session is gone).
    const rendered = await waitForAppShell(page, 30000);
    if (!rendered) {
      const url = page.url();
      const title = await page.title();
      const bodyText = await page.locator('body').innerText().catch(() => '(empty)');
      const bodyHtml = await page.locator('body').innerHTML().catch(() => '(empty)');
      const links = await page.locator('a').count();
      const buttons = await page.locator('button').count();
      const cspHeader = response?.headers()['content-security-policy'] || '(no CSP header)';
      const allHeaders = response ? JSON.stringify(Object.fromEntries(
        Object.entries(response.headers()).filter(([k]) => ['content-security-policy', 'x-content-type-options', 'content-type'].includes(k))
      )) : '(no response captured)';
      console.error(`[DIAGNOSTIC] beforeEach failed to find h1 or viewport`);
      console.error(`  URL: ${url}`);
      console.error(`  Title: ${title}`);
      console.error(`  Links: ${links}, Buttons: ${buttons}`);
      console.error(`  CSP header: ${cspHeader.slice(0, 200)}`);
      console.error(`  Security headers: ${allHeaders}`);
      console.error(`  Failed requests: ${failedRequests.slice(0, 10).join(' | ')}`);
      console.error(`  Console errors (${consoleErrors.length}): ${consoleErrors.slice(0, 5).join(' | ')}`);
      console.error(`  Body text (first 300): ${bodyText.slice(0, 300)}`);
      console.error(`  Body HTML (first 500): ${bodyHtml.slice(0, 500)}`);
      throw new Error(`Page did not render workspace content. URL: ${url}`);
    }

    // Get into a workspace. Shared helper owns the cold-env viewport timeout +
    // the read-after-create reload this used to flake on.
    if (await page.locator('[data-viewport-id]').count() === 0) {
      try {
        createdWorkspaceId = await enterWorkspace(page, 'E2E Test Workspace');
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
    }

    // Reset layout to single viewport via the workspace-state API
    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    if (workspaceId) {
      const defaultLayout = { type: 'viewport', id: 'main', viewport: 'chat' };
      const baseUrl = page.url().split('/workspace')[0];
      const resp = await page.request.put(`${baseUrl}/api/workspace-state/${workspaceId}`, {
        data: { layout_tree: defaultLayout },
      });
      if (!resp.ok()) {
        // If PUT fails (e.g., 401), try DELETE to clear cached state
        await page.request.delete(`${baseUrl}/api/workspace-state/${workspaceId}`);
      }
      await page.reload();
      await page.waitForSelector('[data-viewport-id]', { timeout: 45000 });
    }
  });

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted (shared-cluster hygiene, #587/#638).
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('default viewport renders with type selector', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    await expect(viewport).toBeVisible();

    const header = viewport.locator('div[class*="group/header"]');
    const trigger = header.locator('button').first();
    await expect(trigger).toBeVisible();
  });

  test('switch viewport type via dropdown', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    const trigger = header.locator('button').first();
    await trigger.click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });

    // Pick a type that's different from current (Explorer is always safe)
    const option = dropdown.locator('[role="menuitem"]:has-text("Explorer")');
    await option.click();
    await expect(dropdown).not.toBeVisible();
  });

  test('split viewport horizontally', async ({ page }) => {
    const viewportsBefore = await page.locator('[data-viewport-id]').count();

    const viewport = page.locator('[data-viewport-id]').first();
    const headerArea = viewport.locator('div[class*="group/header"]');
    await headerArea.hover();

    const splitH = viewport.locator('[data-action="split-horizontal"]');
    await splitH.waitFor({ state: 'visible', timeout: 3000 });
    await splitH.click();

    await page.waitForFunction(
      (before) => document.querySelectorAll('[data-viewport-id]').length > before,
      viewportsBefore,
      { timeout: 3000 },
    );
  });

  test('split viewport vertically', async ({ page }) => {
    const viewportsBefore = await page.locator('[data-viewport-id]').count();

    const viewport = page.locator('[data-viewport-id]').first();
    const headerArea = viewport.locator('div[class*="group/header"]');
    await headerArea.hover();
    await page.waitForTimeout(200);

    const splitV = viewport.locator('[data-action="split-vertical"]');
    await splitV.waitFor({ state: 'visible', timeout: 3000 });
    await splitV.click();

    await page.waitForFunction(
      (before) => document.querySelectorAll('[data-viewport-id]').length > before,
      viewportsBefore,
      { timeout: 3000 },
    );
  });

  test('maximize and restore viewport', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const headerArea = viewport.locator('div[class*="group/header"]');
    await headerArea.hover();

    const maximizeBtn = viewport.locator('[title="Maximize"]');
    await maximizeBtn.waitFor({ state: 'visible', timeout: 3000 });
    await maximizeBtn.click();

    // Wait for the Maximize button to disappear (confirms state transition)
    await expect(page.locator('[title="Maximize"]')).toHaveCount(0, { timeout: 5000 });
    // Wait for the Restore button to be stably attached in the new DOM tree
    const restoreBtn = page.locator('[title="Restore"]');
    await restoreBtn.waitFor({ state: 'attached', timeout: 5000 });
    // Force-click bypasses opacity-0 visibility — avoids hover race condition
    await restoreBtn.click({ force: true });

    // Confirm restore completed: Maximize button reappears
    const maximizeBtnAfter = page.locator('[title="Maximize"]').first();
    await maximizeBtnAfter.waitFor({ state: 'attached', timeout: 5000 });
  });

  test('close a split viewport', async ({ page }) => {
    const initialCount = await page.locator('[data-viewport-id]').count();

    // Split the first viewport
    const viewport = page.locator('[data-viewport-id]').first();
    const headerArea = viewport.locator('div[class*="group/header"]');
    await headerArea.hover();
    await page.waitForTimeout(200);

    const splitH = viewport.locator('[data-action="split-horizontal"]');
    await splitH.waitFor({ state: 'visible', timeout: 3000 });
    await splitH.click();

    // Wait for viewport count to increase (split adds at least one)
    await page.waitForFunction(
      (before) => document.querySelectorAll('[data-viewport-id]').length > before,
      initialCount,
      { timeout: 3000 },
    );
    const afterSplit = await page.locator('[data-viewport-id]').count();
    expect(afterSplit).toBeGreaterThan(initialCount);

    // Close a viewport that has the close button
    const closeBtn = page.locator('[data-action="close-viewport"]').first();
    const closeParent = closeBtn.locator('xpath=ancestor::*[@data-viewport-id]');
    const closeHeader = closeParent.locator('div[class*="group/header"]');
    await closeHeader.hover({ force: true });
    await page.waitForTimeout(200);
    await closeBtn.click({ force: true });

    // Viewport count should decrease after close
    await page.waitForFunction(
      (before) => document.querySelectorAll('[data-viewport-id]').length < before,
      afterSplit,
      { timeout: 3000 },
    );
  });

  test('viewport selector shows all expected types', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    const trigger = header.locator('button').first();
    await trigger.click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });

    // Core viewport types available to all users
    const expectedTypes = ['Chat', 'Map', 'Explorer', 'Properties', 'Artifacts', 'Timeline', 'Plans', 'Alerts', 'Data Sources'];
    for (const label of expectedTypes) {
      const item = dropdown.locator(`[role="menuitem"]:has-text("${label}")`);
      await item.scrollIntoViewIfNeeded();
      await expect(item).toBeVisible();
    }
  });

  test('pop-out viewport opens floating window', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const headerArea = viewport.locator('div[class*="group/header"]');
    await headerArea.hover();

    const popOutBtn = viewport.locator('[title="Pop out"]');
    await popOutBtn.waitFor({ state: 'visible', timeout: 3000 });
    await popOutBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 3000 });
  });
});
