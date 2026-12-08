import { test, expect, type Locator, type Page } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';
import {
  ANALYST_EMAIL,
  addMember,
  analystContext,
  listMembers,
  seedSession,
  sessionUser,
} from './_seed';

/**
 * Workspace member management, driven through the Members panel.
 *
 * The seeded platform admin owns a freshly minted workspace; the second user is
 * the seeded analyst (`_seed.ts`), an ordinary user with no platform role. Every
 * change is checked after a reload and against Warden's roster, so a change the
 * panel only shows optimistically fails the test.
 */

/** Open the Members panel from the header Share button. */
async function openMembers(page: Page): Promise<Locator> {
  await page.locator('button[title="Workspace members"]').click();
  const floating = page.locator('[data-floating-viewport]');
  await expect(floating).toBeVisible({ timeout: 5000 });
  return floating;
}

/** Reload the workspace and reopen the Members panel. */
async function reloadMembers(page: Page): Promise<Locator> {
  await page.reload();
  await page.waitForSelector('[data-viewport-id]', { timeout: VIEWPORT_READY_TIMEOUT_MS });
  return openMembers(page);
}

/** Every member row in the panel. */
function memberRows(floating: Locator): Locator {
  return floating.locator('div.px-4.py-3.cursor-pointer');
}

/** The member row showing `text` (an email or name). */
function memberRow(floating: Locator, text: string): Locator {
  return memberRows(floating).filter({ hasText: text });
}

/** A row's role badge. */
function roleBadge(row: Locator): Locator {
  return row.locator('span.rounded-full');
}

/** The Add Member form (innermost element holding its title and search box). */
function addForm(floating: Locator): Locator {
  return floating
    .locator('div')
    .filter({ has: floating.page().getByText('Add Member', { exact: true }) })
    .filter({ has: floating.page().getByPlaceholder('Search by email...') })
    .last();
}

/** Open Add, search for the analyst and pick them from the typeahead. */
async function pickAnalyst(floating: Locator): Promise<Locator> {
  await floating.getByRole('button', { name: 'Add', exact: true }).click();
  const form = addForm(floating);
  await form.getByPlaceholder('Search by email...').fill('e2e-analyst');
  const result = form.locator('div.absolute button', { hasText: ANALYST_EMAIL });
  await expect(result).toBeVisible({ timeout: 10000 });
  await result.click();
  return form;
}

test.describe('Workspace members — owner', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  let workspaceId: string | null = null;
  let analystId: string;

  test.beforeEach(async ({ page }) => {
    // Make sure the analyst exists in the directory before the owner searches.
    analystId = (await seedSession('analyst')).userId;
    try {
      workspaceId = await enterWorkspace(page, 'E2E Members Manage');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('owner adds, re-roles and removes a member, and each change sticks', async ({ page }) => {
    let floating = await openMembers(page);

    // Add the analyst as a viewer.
    const form = await pickAnalyst(floating);
    await expect(form.locator('select')).toHaveValue('viewer');
    await form.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(form).toBeHidden();
    await expect(roleBadge(memberRow(floating, ANALYST_EMAIL))).toHaveText('viewer');

    floating = await reloadMembers(page);
    await expect(roleBadge(memberRow(floating, ANALYST_EMAIL))).toHaveText('viewer');
    expect((await listMembers(page, workspaceId!)).find((m) => m.user_id === analystId)?.role)
      .toBe('viewer');

    // Promote them to member.
    const row = memberRow(floating, ANALYST_EMAIL);
    await row.click();
    await row.getByRole('button', { name: 'Change' }).click();
    await row.locator('select').selectOption('member');
    await expect(roleBadge(row)).toHaveText('member');

    floating = await reloadMembers(page);
    await expect(roleBadge(memberRow(floating, ANALYST_EMAIL))).toHaveText('member');
    expect((await listMembers(page, workspaceId!)).find((m) => m.user_id === analystId)?.role)
      .toBe('member');

    // Remove them.
    await memberRow(floating, ANALYST_EMAIL).click();
    await memberRow(floating, ANALYST_EMAIL).getByRole('button', { name: 'Remove' }).click();
    await floating.getByRole('button', { name: 'Confirm' }).click();
    await expect(memberRow(floating, ANALYST_EMAIL)).toHaveCount(0);

    floating = await reloadMembers(page);
    const owner = await sessionUser(page);
    await expect(memberRow(floating, owner.email)).toHaveCount(1);
    await expect(memberRow(floating, ANALYST_EMAIL)).toHaveCount(0);
    expect((await listMembers(page, workspaceId!)).map((m) => m.user_id)).not.toContain(analystId);
  });

  test('owner sees why a member change was refused', async ({ page }) => {
    const owner = await sessionUser(page);
    const floating = await openMembers(page);
    const ownRow = memberRow(floating, owner.email);
    const alert = floating.getByRole('alert');

    // Removing yourself is refused.
    await ownRow.click();
    await ownRow.getByRole('button', { name: 'Remove' }).click();
    await floating.getByRole('button', { name: 'Confirm' }).click();
    await expect(alert).toContainText('Cannot remove yourself');
    await expect(ownRow).toHaveCount(1);

    // Demoting the last owner is refused. The refused removal left the row
    // selected, so its actions are still offered.
    await ownRow.getByRole('button', { name: 'Change' }).click();
    await ownRow.locator('select').selectOption('member');
    await expect(alert).toContainText('Cannot demote the last owner');
    await expect(roleBadge(ownRow)).toHaveText('owner');

    // Adding someone who joined meanwhile (another tab, another owner) is
    // refused: the panel's roster is stale, so the typeahead still offers them.
    const form = await pickAnalyst(floating);
    await addMember(page, workspaceId!, analystId, 'viewer');
    await form.getByRole('button', { name: 'Add', exact: true }).click();
    await expect(alert).toContainText('already a member');
  });
});

for (const role of ['viewer', 'member'] as const) {
  test.describe(`Workspace members — ${role}`, () => {
    test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

    let workspaceId: string | null = null;

    test.beforeEach(async ({ page }) => {
      try {
        workspaceId = await enterWorkspace(page, `E2E Members ${role}`);
      } catch (e) {
        if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
        throw e;
      }
    });

    test.afterEach(async ({ page }) => {
      await cleanupWorkspace(page, workspaceId);
      workspaceId = null;
    });

    test(`a ${role} sees a read-only member list`, async ({ page, browser }) => {
      const owner = await sessionUser(page);
      const { context, session } = await analystContext(browser);
      try {
        await addMember(page, workspaceId!, session.userId, role);

        const colleague = await context.newPage();
        await colleague.goto(`/workspace/${workspaceId}`);
        await colleague.waitForSelector('[data-viewport-id]', {
          timeout: VIEWPORT_READY_TIMEOUT_MS,
        });
        const floating = await openMembers(colleague);

        await expect(memberRows(floating)).toHaveCount(2);
        await expect(roleBadge(memberRow(floating, owner.email))).toHaveText('owner');
        await expect(roleBadge(memberRow(floating, ANALYST_EMAIL))).toHaveText(role);
        await expect(floating.getByRole('button', { name: 'Add', exact: true })).toHaveCount(0);

        // Selecting a row offers no role change or removal.
        for (const text of [owner.email, ANALYST_EMAIL]) {
          await memberRow(floating, text).click();
          await expect(floating.getByRole('button', { name: 'Change' })).toHaveCount(0);
          await expect(floating.getByRole('button', { name: 'Remove' })).toHaveCount(0);
        }
      } finally {
        await context.close();
      }
    });
  });
}
