import { test, expect } from '@playwright/test';

/**
 * Platform-admin pane E2E — the scoping, against the real app.
 *
 * /admin is a viewport pane whose shell reads the PLATFORM viewport registry.
 * That scoping is the whole mechanism: it is what offers the MCP registry and
 * what keeps chat out, so an operator doing platform work cannot pull an agent in
 * beside a platform mutation.
 *
 * Covered here rather than only in jest because jest mocks the boundaries this
 * depends on — `@/hooks/auth` and the plugin registry — and a mock cannot tell
 * you the real surface behaves. Two bugs shipped today through exactly that gap:
 * a mocked `signInWithOAuth2` that hid a dead login, and store tests that hid an
 * unfiltered agent tool menu. This drives the browser against the deployed app,
 * the real plugin registry, and a real platform-admin session.
 *
 * The suite's auth setup seeds role `admin` by default (see auth.setup.ts), so
 * the session here is a platform admin. A non-admin is redirected away by
 * app/admin/layout.tsx, and Xylem re-checks every action regardless.
 *
 * No workspace is entered or created: nothing under /admin is workspace-scoped,
 * which is the point, so there is nothing to clean up afterwards.
 */

test.describe('Platform admin pane', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/admin');
    // The pane renders a viewport; wait for that rather than a fixed timeout.
    await expect(page.locator('[data-viewport-id]').first()).toBeVisible({
      timeout: 30_000,
    });
  });

  test('renders the MCP registry as a viewport', async ({ page }) => {
    // The registry explorer, not the old bespoke table.
    await expect(page.getByText(/MCP Registry/i).first()).toBeVisible({
      timeout: 15_000,
    });
  });

  test('lists registered MCP servers from the live gateway', async ({ page }) => {
    // A populated registry is part of a working stack, so an empty pane here is
    // a regression rather than an acceptable state. Assert a real server, not
    // merely that a container rendered.
    // Matched on the DISPLAY NAME, which is what the explorer renders
    // (`server.name || server.id`) — not the id. The registry returns
    // "Xylem Workspace" for id "xylem-workspace".
    const serverRow = page.getByText(/Xylem Workspace|Spatial Analytics/).first();
    await expect(serverRow).toBeVisible({ timeout: 20_000 });
  });

  test('offers no chat viewport — the scoping, in a browser', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    await header.locator('button').first().click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });

    // The regression guard for the whole design. If the pane ever reads the
    // workspace registry, Chat appears here and the two surfaces have collapsed
    // back into one.
    await expect(
      dropdown.locator('[role="menuitem"]:text-is("Chat")'),
    ).toHaveCount(0);
    await expect(
      dropdown.locator('[role="menuitem"]:text-is("Map")'),
    ).toHaveCount(0);
  });

  test('offers the platform viewports it does own', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    await header.locator('button').first().click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });

    // Paired with the test above on purpose: an empty menu would satisfy
    // "no Chat" while proving the registry never loaded at all.
    await expect(
      dropdown.locator('[role="menuitem"]:has-text("MCP Registry")'),
    ).toBeVisible();
  });

  test('a server expands to the tools an agent can reach', async ({ page }) => {
    const serverRow = page.getByRole('button', { name: /Xylem Workspace/ });
    await expect(serverRow).toBeVisible({ timeout: 20_000 });
    await serverRow.click();

    // The tools facet — the thing the previous explorer could never show,
    // because it read fields the API never returned.
    await expect(
      page.getByText(/SearchTools|ListWorkspaceDatasets|GetDatasetSchema/).first(),
    ).toBeVisible({ timeout: 15_000 });
  });

  test('a tool expands to the schema an agent is handed', async ({ page }) => {
    const serverRow = page.getByRole('button', { name: /Xylem Workspace/ });
    await expect(serverRow).toBeVisible({ timeout: 20_000 });
    await serverRow.click();

    const tool = page.getByRole('button', { name: /SearchTools/ });
    await expect(tool).toBeVisible({ timeout: 15_000 });
    await tool.click();

    // Drilling into a tool is the exploration this pane exists for, and it is
    // what the previous explorer could never do: it rendered `tools` and
    // `tool_count` fields the API has never returned.
    await expect(page.getByText(/Input schema/i).first()).toBeVisible({
      timeout: 10_000,
    });
  });

  /**
   * Curation controls are NOT asserted here, deliberately.
   *
   * They follow the API's `curatable_by_me`, which Xylem derives from the
   * caller's token. This suite's identity is a synthetic seeded user
   * (`e2e-admin@fangorn.test`) whose `users.role` drives the UI's `isAdmin` —
   * which is why the operations tab renders above — while the API's authority
   * comes from realm claims on the token. For a synthetic user those two need
   * not agree, and observing the button's absence would prove nothing about the
   * product.
   *
   * That gap is itself worth noting rather than papering over: the facet tab list
   * comes from the UI's role while the actions inside come from the API's, so a
   * disagreement shows an operator a tab whose contents 403. The integration
   * suite covers the API side properly, against a real Keycloak admin
   * (`TestCuratableByMeIsHonest`, which compares the flag to what the write
   * actually does).
   */
});
