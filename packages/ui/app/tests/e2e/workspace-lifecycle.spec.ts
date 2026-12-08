import { test, expect, type Page } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';
import { getWorkspace, listMembers, sessionUser } from './_seed';

/**
 * Workspace lifecycle through the UI: create from Home, switch from the header
 * picker, rename and delete from Manage. Each outcome is checked in the UI after
 * a reload and against Warden, so a change shown only client-side fails.
 */

/** The workspace id in a `/workspace/<id>` URL. */
function workspaceIdFromUrl(page: Page): string | null {
  return page.url().match(/workspace\/([^/?#]+)/)?.[1] ?? null;
}

/** The Home card for the workspace named `name`. */
function homeCard(page: Page, name: string) {
  return page.locator('[data-testid="workspace-card"]').filter({
    has: page.locator('h3', { hasText: new RegExp(`^${escapeRe(name)}$`) }),
  });
}

/** The header workspace picker's trigger. */
function pickerTrigger(page: Page) {
  return page.locator('header button[aria-haspopup="menu"]').filter({
    has: page.locator('svg.lucide-layers'),
  });
}

function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

test.describe('Workspace lifecycle', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  const minted: (string | null)[] = [];

  /** Mint a workspace through the UI and remember it for cleanup. */
  async function mint(page: Page, name: string): Promise<string> {
    try {
      const id = await enterWorkspace(page, name);
      minted.push(id);
      return id!;
    } catch (e) {
      if (e instanceof EnterWorkspaceError) minted.push(e.workspaceId);
      throw e;
    }
  }

  test.afterEach(async ({ page }) => {
    for (const id of minted.splice(0)) await cleanupWorkspace(page, id);
  });

  test('create workspace from Home creates a team workspace and opens it', async ({ page }) => {
    const name = `E2E Create ${Date.now()}`;
    await page.goto('/home');
    await page.locator('button:has-text("Create workspace")').click();
    await page.locator('#ws-name').fill(name);
    await page.locator('button[type="submit"]:has-text("Create")').click();

    await expect(page).toHaveURL(/\/workspace\/[^/?#]+/, { timeout: VIEWPORT_READY_TIMEOUT_MS });
    const id = workspaceIdFromUrl(page)!;
    minted.push(id);
    await page.waitForSelector('[data-viewport-id]', { timeout: VIEWPORT_READY_TIMEOUT_MS });
    await expect(pickerTrigger(page)).toContainText(name);

    const ws = await getWorkspace(page, id);
    expect(ws?.name).toBe(name);
    expect(ws?.workspace_type).toBe('team');
    const me = await sessionUser(page);
    expect(await listMembers(page, id)).toEqual([
      expect.objectContaining({ user_id: me.id, role: 'owner' }),
    ]);

    await page.goto('/home');
    await expect(homeCard(page, name)).toContainText('owner', { timeout: 15000 });
  });

  test('switching from the header picker lands in the other workspace', async ({ page }) => {
    const firstId = await mint(page, 'E2E Picker A');
    const first = (await getWorkspace(page, firstId))!;
    const secondId = await mint(page, 'E2E Picker B');
    await expect(pickerTrigger(page)).toContainText('E2E Picker B');

    await pickerTrigger(page).click();
    const menu = page.locator('[role="menu"]');
    await expect(menu.getByRole('menuitem', { name: /E2E Picker B.*current/ })).toBeVisible();
    await menu.getByRole('menuitem', { name: first.name }).click();

    await expect(page).toHaveURL(new RegExp(`/workspace/${firstId}$`));
    expect(workspaceIdFromUrl(page)).not.toBe(secondId);
    await page.waitForSelector('[data-viewport-id]', { timeout: VIEWPORT_READY_TIMEOUT_MS });
    await expect(pickerTrigger(page)).toContainText(first.name);
  });

  test('owner renames and then deletes a workspace from Manage', async ({ page }) => {
    const id = await mint(page, 'E2E Manage');
    const original = (await getWorkspace(page, id))!.name;
    const renamed = `E2E Renamed ${Date.now()}`;

    await page.goto('/home');
    await homeCard(page, original).locator('button[title="Manage workspace"]').click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText(id);
    await dialog.locator('button[title="Edit name"]').click();
    await dialog.locator('#manage-ws-name').fill(renamed);
    await dialog.getByRole('button', { name: 'Save' }).click();
    await expect(dialog).toBeHidden();

    await expect(homeCard(page, renamed)).toHaveCount(1);
    await expect(homeCard(page, original)).toHaveCount(0);
    await page.reload();
    await expect(homeCard(page, renamed)).toHaveCount(1, { timeout: 15000 });
    expect((await getWorkspace(page, id))?.name).toBe(renamed);

    await homeCard(page, renamed).locator('button[title="Manage workspace"]').click();
    await expect(dialog).toContainText(id);
    await dialog.locator('button[title="Delete workspace"]').click();
    await dialog.getByRole('button', { name: 'Confirm' }).click();
    await expect(dialog).toBeHidden();

    await expect(homeCard(page, renamed)).toHaveCount(0);
    await page.reload();
    await expect(page.locator('h1', { hasText: 'Workspaces' })).toBeVisible({ timeout: 15000 });
    await expect(page.locator('[data-testid="workspace-card"]').first()).toBeVisible();
    await expect(homeCard(page, renamed)).toHaveCount(0);
    expect(await getWorkspace(page, id)).toBeNull();
    minted.splice(minted.indexOf(id), 1);
  });
});
