import { test, expect } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Grafana viewport scoping E2E — System Metrics is platform-admin surface only.
 *
 * The "grafana" viewport contribution is platform-scoped, so the /admin pane's
 * type switcher offers it and the workspace shell's does not. Server-side the
 * gateway's Grafana SecurityPolicy runs Warden's platform-admin ext_authz
 * variant, so the UI scoping and the network boundary agree.
 *
 * The suite's auth setup seeds role `admin` by default (see auth.setup.ts), so
 * this session sees the admin pane; the workspace-shell assertion holds for
 * every role — platform viewports never appear in the workspace registry.
 */

async function openTypeSwitcher(page: import('@playwright/test').Page) {
  const viewport = page.locator('[data-viewport-id]').first();
  const header = viewport.locator('div[class*="group/header"]');
  await header.hover();
  await page.waitForTimeout(200);
  await header.locator('button').first().click({ force: true });

  const dropdown = page.locator('[role="menu"]');
  await expect(dropdown).toBeVisible({ timeout: 5000 });
  return dropdown;
}

test.describe('Grafana platform scoping — admin pane', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/admin');
    await expect(page.locator('[data-viewport-id]').first()).toBeVisible({
      timeout: 30_000,
    });
  });

  test('the admin pane offers System Metrics and switches to it', async ({
    page,
  }) => {
    const dropdown = await openTypeSwitcher(page);

    const item = dropdown.locator(
      '[role="menuitem"]:has-text("System Metrics")',
    );
    await expect(item).toBeVisible();

    await item.click();

    // The header bar label is the signal the user sees (mirrors
    // VIEWPORT_LABELS); assert against the header, not the whole subtree.
    const header = page
      .locator('[data-viewport-id]')
      .first()
      .locator('div[class*="group/header"]');
    await expect(header.getByText('System Metrics')).toBeVisible({
      timeout: 10_000,
    });
  });
});

test.describe('Grafana platform scoping — workspace shell', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  let workspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    try {
      workspaceId = await enterWorkspace(page, 'E2E Grafana Scope Test');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('the workspace type switcher no longer offers System Metrics', async ({
    page,
  }) => {
    const dropdown = await openTypeSwitcher(page);

    // Positive control first: an unloaded registry would show an empty menu
    // and false-pass the absence check below.
    await expect(
      dropdown.locator('[role="menuitem"]:text-is("Chat")'),
    ).toBeVisible();

    await expect(
      dropdown.locator('[role="menuitem"]:text-is("System Metrics")'),
    ).toHaveCount(0);
  });
});
