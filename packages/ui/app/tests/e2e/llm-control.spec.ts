import { test, expect } from '@playwright/test';

/**
 * LLM Control viewport E2E — the platform LLM policy surface, in a browser.
 *
 * /admin is a viewport pane over the PLATFORM viewport registry, and
 * `llm-control` is registered there with scope: "platform" — so the type
 * switcher offering "LLM Control" is itself the registration-and-scoping
 * proof, the same mechanism admin-pane.spec.ts guards for the MCP registry.
 *
 * The facet content reads Entmoot's /admin/llm routes through the live Warden
 * platform-admin gate: a rendered routing revision or discovery state is a
 * real authenticated round-trip, not a mocked one.
 *
 * The suite's auth setup seeds role `admin` (auth.setup.ts), so the session is
 * a platform admin. No workspace is entered or created: nothing under /admin
 * is workspace-scoped, so there is nothing to clean up afterwards.
 */

test.describe('LLM Control viewport', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/admin');
    await expect(page.locator('[data-viewport-id]').first()).toBeVisible({
      timeout: 30_000,
    });

    // Switch the first viewport to LLM Control through the real affordance —
    // the header's type menu. The menu item existing at all is the
    // registration + platform-scope proof.
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    await header.locator('button').first().click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });
    const item = dropdown.locator('[role="menuitem"]:has-text("LLM Control")');
    await expect(item).toBeVisible();
    await item.click();
  });

  test('renders the control with its four capability-computed facets', async ({
    page,
  }) => {
    await expect(page.getByText('LLM Control').first()).toBeVisible({
      timeout: 15_000,
    });
    // The facet tab bar is the PDR-002 surface: all four exist for a platform
    // admin, computed as data rather than scattered role branches.
    for (const facet of ['routing', 'governance', 'discovery', 'history']) {
      await expect(
        page.getByRole('button', { name: facet, exact: true }),
      ).toBeVisible({ timeout: 10_000 });
    }
  });

  test('routing facet round-trips the live settings through the Warden gate', async ({
    page,
  }) => {
    // The revision line only renders from a successful authenticated GET of
    // /admin/llm/settings — Warden's platform-admin gate, exercised for real.
    await expect(page.getByText(/Routing chain — revision \d+/)).toBeVisible({
      timeout: 15_000,
    });
  });

  test('discovery facet shows a legitimate catalog state and its refresh affordance', async ({
    page,
  }) => {
    await page.getByRole('button', { name: 'discovery', exact: true }).click();

    // Exactly one of the legitimate states: never-ran empty state, a
    // completed-but-empty discovery, or a populated table (its sortable "Model"
    // column header only renders when rows exist). All three assert real
    // content; none skips.
    const neverRan = page.getByText(/No discovery has run/);
    const foundNone = page.getByText(/Discovery found no models/);
    const tableHeader = page.getByRole('button', { name: 'Sort by Model' });
    await expect(neverRan.or(foundNone).or(tableHeader).first()).toBeVisible({
      timeout: 15_000,
    });

    // Whatever the state, discovery is admin-triggered: both scope choices
    // must be offered.
    await expect(
      page.getByRole('button', { name: /Refresh this region/ }),
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: /Refresh all regions/ }),
    ).toBeVisible();
  });
});
