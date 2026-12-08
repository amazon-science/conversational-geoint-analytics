import { test, expect } from '@playwright/test';

/**
 * Xylem tool curation E2E — the override editor and the registry audit facet,
 * against the real gateway.
 *
 * Covered here rather than only in jest because the jest suite mocks the
 * gateway client, and a mock cannot tell you that a PUT override document the
 * UI serializes is one Xylem accepts and heartwood merges. The editor's
 * contract — an emptied field is ABSENT from the body, `hidden` is re-sent on
 * every save — only means anything against the real merge.
 *
 * The suite's auth setup seeds role `admin` (see auth.setup.ts), so the tabs
 * render. The API side of curation follows `curatable_by_me`, derived from the
 * caller's token; on a local dev cluster the seeded admin carries both the UI
 * role and the API authority, which is what lets the edit test drive a real
 * write (admin-pane.spec.ts documents that the two need not agree on every
 * environment).
 *
 * No workspace is entered or created: nothing under /admin is workspace-scoped,
 * so there is nothing to clean up afterwards — except the override this suite
 * writes, which it reverts via Reset so the shared registry stays uncurated
 * and the spec stays re-runnable.
 */

test.describe('MCP tool curation', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/admin');
    await expect(page.locator('[data-viewport-id]').first()).toBeVisible({
      timeout: 30_000,
    });
  });

  test('an admin edits a tool description and sees the curated badge', async ({
    page,
  }) => {
    const runTag = `curated by e2e run ${Date.now()}`;

    // No seeding needed: the Xylem Workspace server and its SearchTools tool
    // are declared in the Helm chart, so register-servers.sh guarantees them
    // on every deployed cluster this suite runs against.
    const serverRow = page.getByRole('button', { name: /Xylem Workspace/ });
    await expect(serverRow).toBeVisible({ timeout: 20_000 });
    await serverRow.click();

    const toolRow = page.getByRole('button', { name: /SearchTools/ });
    await expect(toolRow).toBeVisible({ timeout: 15_000 });
    // The row's container holds both the header button (which carries the
    // badge) and the expanded panel (which carries the wording). Every
    // curation assertion is scoped to it: the shared cluster accumulates
    // overrides on other tools, so a page-global "curated" can false-pass off
    // an unrelated row and a page-global zero-count can fail off one.
    const toolRowContainer = toolRow.locator('..');
    await toolRow.click();

    await toolRowContainer.getByRole('button', { name: 'Edit' }).click();

    const description = toolRowContainer.getByLabel('Effective description');
    await expect(description).toBeVisible();
    await description.fill(runTag);
    await toolRowContainer.getByRole('button', { name: 'Save' }).click();

    // The write round-trips: the row re-reads the effective definition and the
    // curated badge appears — a claim about the registry, not about the form.
    await expect(toolRow.getByText('curated')).toBeVisible({
      timeout: 15_000,
    });
    await expect(toolRowContainer.getByText(runTag)).toBeVisible({
      timeout: 15_000,
    });

    // Cleanup that is itself an assertion: Reset reverts to exactly what the
    // server advertises, so this row's badge and run-tagged wording both
    // clear.
    await toolRowContainer.getByRole('button', { name: 'Reset' }).click();
    await expect(toolRow.getByText('curated')).toHaveCount(0, {
      timeout: 15_000,
    });
    await expect(toolRowContainer.getByText(runTag)).toHaveCount(0, {
      timeout: 15_000,
    });
  });

  test('the audit facet loads real scoping data', async ({ page }) => {
    await page.getByRole('button', { name: 'audit' }).click();

    // Loaded data, not element existence: either the summary line over real
    // counts or the explicit empty state.
    await expect(
      page
        .getByText(/\d+ of \d+ tools unscoped/)
        .or(page.getByText('No unscoped tools.'))
        .first(),
    ).toBeVisible({ timeout: 20_000 });
  });
});
