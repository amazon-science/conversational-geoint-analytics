import { test, expect } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';
import { ANALYST_EMAIL, seedSession, sessionUser } from './_seed';

/**
 * Members viewport E2E tests — validates the share button and members
 * management viewport work end-to-end against a running cluster.
 *
 * Tests:
 * 1. Share button appears in header when inside a workspace
 * 2. Clicking share opens the floating members viewport
 * 3. Members list loads and shows exactly the workspace owner
 * 4. Add member form opens; user search finds a seeded user
 * 5. Members viewport accessible via viewport type selector
 *
 * Owner-gated — the toolbar "Add" button renders only when the user's role in
 * *this* workspace is `owner` (members-viewport.tsx `isOwner`; a platform admin
 * is not implicitly an owner): add button opens the form, user search
 * typeahead, cancel dismisses the form. These hold because beforeEach creates a
 * fresh workspace via `enterWorkspace`, which makes the seeded user its owner.
 */

test.describe('Members viewport', () => {
  // A cold workspace entry can take longer than the 60s project default; give
  // beforeEach room for one full entry. A degraded entry is recovered by the
  // project's `retries: 2` (which re-runs this beforeEach with a fresh mint).
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  let workspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // Enter (or create) a workspace and wait for a viewport — shared helper owns
    // the cold-env timeout + read-after-create reload that this used to flake on.
    try {
      workspaceId = await enterWorkspace(page, 'E2E Members Test');
    } catch (e) {
      // Capture the workspace we DID mint so afterEach still archives it.
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted so it doesn't accumulate on the
    // shared cluster (the #587/#638 leak). Best-effort.
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('share button visible in header when workspace active', async ({ page }) => {
    const shareBtn = page.locator('button[title="Workspace members"]');
    await expect(shareBtn).toBeVisible({ timeout: 5000 });
  });

  test('share button not visible on home page', async ({ page }) => {
    await page.goto('/home');
    await page.waitForSelector('h1', { timeout: 15000 });

    const shareBtn = page.locator('button[title="Workspace members"]');
    await expect(shareBtn).toHaveCount(0);
  });

  test('clicking share opens floating members viewport', async ({ page }) => {
    const shareBtn = page.locator('button[title="Workspace members"]');
    await shareBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });
  });

  test('clicking share again closes floating viewport', async ({ page }) => {
    const shareBtn = page.locator('button[title="Workspace members"]');

    // Open
    await shareBtn.click();
    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });

    // Close
    await shareBtn.click();
    await expect(floating).not.toBeVisible({ timeout: 3000 });
  });

  test('members list shows the owner as the only member', async ({ page }) => {
    const owner = await sessionUser(page);
    const shareBtn = page.locator('button[title="Workspace members"]');
    await shareBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });

    // A fresh workspace has exactly one member: the seeded user, as owner.
    const rows = floating.locator('div.px-4.py-3.cursor-pointer');
    await expect(rows).toHaveCount(1, { timeout: 10000 });
    await expect(rows.first()).toContainText(owner.email);
    await expect(rows.first().locator('span.rounded-full')).toHaveText('owner');
  });

  test('add button opens the add member form', async ({ page }) => {
    const shareBtn = page.locator('button[title="Workspace members"]');
    await shareBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });

    // Click the Add button in the toolbar
    const addBtn = floating.locator('button:has-text("Add")');
    await expect(addBtn).toBeVisible({ timeout: 5000 });
    await addBtn.click();

    // Verify the add form appears with search input
    const searchInput = floating.locator('input[placeholder="Search by email..."]');
    await expect(searchInput).toBeVisible({ timeout: 3000 });
  });

  test('user search typeahead finds a seeded user by email', async ({ page }) => {
    // The analyst exists in the directory once seeded; search must find them.
    await seedSession('analyst');
    const shareBtn = page.locator('button[title="Workspace members"]');
    await shareBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });

    const addBtn = floating.locator('button:has-text("Add")');
    await addBtn.click();

    const searchInput = floating.locator('input[placeholder="Search by email..."]');
    await searchInput.fill('e2e-analyst');

    const dropdown = floating.locator('div[class*="absolute z-50"]');
    await expect(dropdown.locator('button', { hasText: ANALYST_EMAIL })).toBeVisible({
      timeout: 10000,
    });
  });

  test('members viewport accessible via viewport type selector', async ({ page }) => {
    const viewport = page.locator('[data-viewport-id]').first();
    const header = viewport.locator('div[class*="group/header"]');
    await header.hover();
    await page.waitForTimeout(200);
    const trigger = header.locator('button').first();
    await trigger.click({ force: true });

    const dropdown = page.locator('[role="menu"]');
    await expect(dropdown).toBeVisible({ timeout: 5000 });

    const membersOption = dropdown.locator('[role="menuitem"]:has-text("Members")');
    await membersOption.scrollIntoViewIfNeeded();
    await expect(membersOption).toBeVisible();
  });

  test('cancel button dismisses add member form', async ({ page }) => {
    const shareBtn = page.locator('button[title="Workspace members"]');
    await shareBtn.click();

    const floating = page.locator('[data-floating-viewport]');
    await expect(floating).toBeVisible({ timeout: 5000 });

    const addBtn = floating.locator('button:has-text("Add")');
    await addBtn.click();

    const searchInput = floating.locator('input[placeholder="Search by email..."]');
    await expect(searchInput).toBeVisible({ timeout: 3000 });

    const cancelBtn = floating.locator('button:has-text("Cancel")');
    await cancelBtn.click();

    await expect(searchInput).not.toBeVisible({ timeout: 3000 });
  });
});
