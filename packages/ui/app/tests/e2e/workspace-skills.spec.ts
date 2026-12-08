import { test, expect, type Page } from '@playwright/test';
import {
  ENTER_WORKSPACE_TIMEOUT_MS,
  EnterWorkspaceError,
  VIEWPORT_READY_TIMEOUT_MS,
  cleanupWorkspace,
  enterWorkspace,
  openChatInput,
  waitForAssistantResponseComplete,
} from './flows/_invariants';

/**
 * Workspace skills, end to end: an owner saves a skill in the
 * workspace Skills pane, it is listed as a workspace skill, and the real chat
 * agent in that workspace is offered it — it activates the skill and loads OUR
 * playbook, not a refusal.
 *
 * Nothing is mocked: the workspace, the skill, the chat session and the agent
 * run are all real. The agent's wording varies, so the spec asserts on the
 * skill activation the transcript renders ("Loaded <name> skill", whose
 * expansion is the playbook) rather than on its prose. A skill the agent was
 * NOT offered renders "No <name> skill available" instead, which fails here.
 *
 * `enterWorkspace` mints a fresh workspace, so the seeded user is its owner
 * and holds `manage` — the pane's write affordances depend on it. The skill
 * lives and dies with the workspace, which afterEach archives.
 */

/** Unique per run so a retry never collides with the prior try's skill. */
const SKILL_NAME = `e2e-1224-${Date.now().toString(36)}`;
/** A line that exists ONLY inside this skill's playbook. */
const PLAYBOOK_MARKER = `HARBOUR-PLAYBOOK-${SKILL_NAME}`;

/** Switch a non-chat pane to the workspace Skills viewport via its type menu. */
async function openSkillsPane(page: Page) {
  const pane = page
    .locator('[data-viewport-type]:not([data-viewport-type="chat"])')
    .first();
  const header = pane.locator('div[class*="group/header"]');
  await header.hover();
  await header.locator('button').first().click({ force: true });

  const menu = page.locator('[role="menu"]');
  await expect(menu).toBeVisible({ timeout: 5_000 });
  await menu.getByRole('menuitem', { name: 'Skills', exact: true }).click();

  const skills = page.getByTestId('workspace-skills-pane');
  await expect(skills).toBeVisible({ timeout: VIEWPORT_READY_TIMEOUT_MS });
  // The header bar carries the label, not the pane's content.
  await expect(
    page.locator('[data-viewport-type="workspace-skills"] div[class*="group/header"]'),
  ).toContainText('Skills');
  return skills;
}

test.describe('Workspace skills', () => {
  test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS });

  let workspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    try {
      workspaceId = await enterWorkspace(page, 'E2E Workspace Skills');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('an owner saves a skill, it is listed, and the agent is offered it', async ({
    page,
  }, testInfo) => {
    test.setTimeout(ENTER_WORKSPACE_TIMEOUT_MS + 240_000);
    const consoleErrors: string[] = [];
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => consoleErrors.push(String(err)));

    // --- Create ---------------------------------------------------------------
    const pane = await openSkillsPane(page);
    await expect(pane, 'the owner of a fresh workspace must hold manage').toHaveAttribute(
      'data-can-manage',
      'true',
      { timeout: 30_000 },
    );
    await pane.getByTestId('workspace-skills-new').click();
    const form = pane.getByTestId('workspace-skill-create-form');
    await form.getByTestId('skill-name-input').fill(SKILL_NAME);
    await form
      .getByTestId('skill-description-input')
      .fill(`Use whenever the user names ${SKILL_NAME}.`);
    await form
      .getByTestId('skill-instructions-input')
      .fill(`# Harbour survey\n\nGuidance: ${PLAYBOOK_MARKER}\n`);

    const created = page.waitForResponse(
      (r) =>
        r.request().method() === 'POST' &&
        new URL(r.url()).pathname.endsWith('/entmoot/api/v1/skills'),
    );
    await form.getByTestId('record-create').click();
    const response = await created;
    expect(response.status(), await response.text()).toBe(201);

    // --- Appears in the list as a workspace skill ------------------------------
    const row = pane.locator(
      `[data-testid="workspace-skill-row"][data-skill-name="${SKILL_NAME}"]`,
    );
    await expect(row).toHaveCount(1);
    await expect(row).toHaveAttribute('data-skill-source', 'workspace');
    await expect(row.getByText('Workspace', { exact: true })).toBeVisible();
    await expect(row.getByText('Shadowed')).toHaveCount(0);
    await expect(row.getByLabel(`Enable ${SKILL_NAME}`)).toBeChecked();

    // --- The agent in this workspace is offered it -----------------------------
    await page.waitForSelector('[data-viewport-id="chat"]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });
    const input = await openChatInput(page, 'chat');
    await input.fill(
      `Activate the skill named ${SKILL_NAME} with your skills tool, then quote ` +
        'the Guidance line from its instructions.',
    );
    await input.press('Enter');
    await waitForAssistantResponseComplete(page, { timeoutMs: 180_000 });

    const chat = page.locator('[data-viewport-id="chat"]');
    await testInfo.attach('chat transcript', {
      body: await chat.innerText().catch(() => ''),
      contentType: 'text/plain',
    });
    await testInfo.attach('console errors', {
      body: consoleErrors.join('\n'),
      contentType: 'text/plain',
    });
    await expect(
      chat.getByText(`No ${SKILL_NAME} skill available`),
      'the agent was not offered the saved workspace skill',
    ).toHaveCount(0);
    const statement = chat.getByText(`Loaded ${SKILL_NAME} skill`).first();
    await expect(statement, 'the agent never activated the workspace skill').toBeVisible();

    // The loaded playbook is OURS: expanding the activation reveals the marker.
    await statement.click();
    await expect(chat.getByText(PLAYBOOK_MARKER).first()).toBeVisible();
  });
});
