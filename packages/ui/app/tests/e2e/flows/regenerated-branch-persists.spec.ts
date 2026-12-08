import { test, expect } from '@playwright/test';
import {
  cleanupWorkspace,
  EnterWorkspaceError,
  latestAssistantMessageId,
  messagesAreMonotonic,
  openChatInput,
  openWorkspace,
  snapshotMessageCount,
  viewportsPresent,
  waitForAssistantAnswer,
} from './_invariants';
import * as narrate from './_narrate';

/**
 * UX regression flow for #490: a regenerated chat branch survives a page reload.
 *
 * The reported bug: after regenerating a response, the new branch renders
 * correctly, but a page refresh reverts the conversation to the OLD branch.
 * Root cause was `fetchMessages` rebuilding the active path oldest-first; the
 * fix follows the newest branch by default and persists the viewed branch's
 * leaf in localStorage so reload restores the exact branch the analyst saw.
 *
 * This is the end-to-end reproduction Duncan asked for — it drives the real
 * user journey against a live cluster and asserts the fix on BOTH directions:
 *
 *   1. Regenerate → a second branch exists (counter shows "2/2"), the newest is
 *      shown → RELOAD → still on the regenerated (newest) branch, not reverted.
 *   2. Navigate BACK to the original branch ("1/2") → RELOAD → still on that
 *      older branch (the persisted leaf wins over the newest-branch default).
 *
 * The branch counter (`[data-testid="branch-counter"]`) renders on the
 * ASSISTANT message once it has sibling responses under the reused request
 * (#614 topology); regenerate is the response action bar
 * (`[data-testid="regenerate"]`). Auth comes from auth.setup.ts (chromium
 * project). Runs only where OAuth/session seeding gives us an authenticated app.
 */

const QUESTION = 'In one short sentence, what is a good use for a map?';
const FOLLOW_UP = 'In one short sentence, what is a good use for a chart?';

test.describe('Flow: regenerated branch persists across reload (#490)', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    // Archive the workspace this test minted (shared-cluster hygiene, #587/#638).
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('regenerate creates a branch that survives reload, and navigating back also persists', async ({
    page,
  }, testInfo) => {
    // Three live-agent turns (ask, follow-up, regenerate) plus two reloads far
    // exceed the default 60s per-test cap; give the journey room.
    test.setTimeout(420_000);

    narrate.describeFlow(
      'Regenerated branch persists across reload',
      'Open a workspace and start a new chat',
      `Ask: "${QUESTION}", then follow up: "${FOLLOW_UP}"`,
      'Regenerate the follow-up answer (creates a second branch, counter shows 2/2)',
      'Reload the page — the regenerated (newest) branch must still show',
      'Navigate back to the original branch (1/2) and reload — it must persist too',
    );

    const consoleErrors: string[] = [];
    page.on('console', (m) => m.type() === 'error' && consoleErrors.push(m.text()));
    page.on('pageerror', (e) => consoleErrors.push(`PAGE ERROR: ${e.message}`));

    // Clear stale JWE session cookies so Better Auth revalidates against the DB
    // (multi-replica safety — mirrors the other flow specs).
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // --- Step 1: open a workspace and a fresh chat ---------------------------
    try {
      createdWorkspaceId = await openWorkspace(page);
    } catch (e) {
      if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
      throw e;
    }
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15000 });
    await viewportsPresent(page, ['chat']);

    const chat = page.locator('[data-viewport-id="chat"]');
    const input = await openChatInput(page, 'chat');

    // --- Step 2: ask, then follow up -----------------------------------------
    // Regeneration branches at the *request's parent*. We regenerate the
    // FOLLOW-UP turn (whose request is parented to the first answer) so the new
    // branch is a mid-conversation sibling — the exact #490 scenario. A
    // regenerated FIRST turn would create sibling ROOTS, which the branch
    // counter deliberately does not render (getMessageSiblings ignores roots).
    const messagesBefore = await snapshotMessageCount(chat);
    const assistantBeforeFirstTurn = await latestAssistantMessageId(page);
    await input.fill(QUESTION);
    await input.press('Enter');

    await expect
      .poll(async () => chat.locator('[data-message-id]').count(), {
        timeout: 120_000,
        message: 'agent never produced a message',
      })
      .toBeGreaterThan(messagesBefore);

    const firstAnswer = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: assistantBeforeFirstTurn,
    });
    narrate.turn(1, QUESTION, firstAnswer);
    expect(firstAnswer.length, 'first answer was empty').toBeGreaterThan(0);

    const messagesAfterFirst = await snapshotMessageCount(chat);
    const assistantBeforeFollowUp = await latestAssistantMessageId(page);
    await input.fill(FOLLOW_UP);
    await input.press('Enter');

    await expect
      .poll(async () => chat.locator('[data-message-id]').count(), {
        timeout: 120_000,
        message: 'follow-up produced no new message',
      })
      .toBeGreaterThan(messagesAfterFirst);

    const followUpAnswer = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: assistantBeforeFollowUp,
    });
    narrate.turn(2, FOLLOW_UP, followUpAnswer);
    expect(followUpAnswer.length, 'follow-up answer was empty').toBeGreaterThan(0);

    // Before regeneration every turn is linear, so no branch counter is shown.
    await expect(page.locator('[data-testid="branch-counter"]')).toHaveCount(0);

    // --- Step 3: regenerate the follow-up → a second sibling branch ----------
    // The last assistant message is the follow-up answer; regenerating it forks
    // the follow-up request, producing a mid-conversation sibling branch.
    const assistantBeforeRegenerate = await latestAssistantMessageId(page);
    const regenerate = page.locator('[data-testid="regenerate"]').last();
    await regenerate.scrollIntoViewIfNeeded();
    await regenerate.click();

    // The branch counter appears once the second branch exists. Wait for it to
    // report two branches with the newest (2/2) selected.
    const counter = page.locator('[data-testid="branch-counter"]').last();
    await expect(counter, 'branch counter should appear after regenerate').toBeVisible({
      timeout: 120_000,
    });
    await expect(counter, 'regenerated branch should be selected (2/2)').toHaveText(
      '2/2',
      { timeout: 120_000 },
    );

    // Let the regenerated answer settle so it is fully persisted server-side.
    const regeneratedAnswer = await waitForAssistantAnswer(page, {
      afterAssistantMessageId: assistantBeforeRegenerate,
    });
    narrate.turn(3, '(regenerate follow-up)', regeneratedAnswer);

    // --- Step 4: reload → regenerated (newest) branch persists ---------------
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15000 });

    const counterAfterReload = page.locator('[data-testid="branch-counter"]').last();
    await expect(
      counterAfterReload,
      'after reload the regenerated branch (2/2) must still be shown, not reverted to 1/2',
    ).toHaveText('2/2', { timeout: 30000 });

    // --- Step 5: navigate back to the original branch, reload, persist -------
    // The persisted-leaf path: an analyst who navigates back to an older branch
    // must land on it again after reload, overriding the newest-branch default.
    await page.locator('[data-testid="branch-prev"]').last().click();
    await expect(
      page.locator('[data-testid="branch-counter"]').last(),
      'previous arrow should select the original branch (1/2)',
    ).toHaveText('1/2', { timeout: 30000 });

    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15000 });

    await expect(
      page.locator('[data-testid="branch-counter"]').last(),
      'after reload the original branch (1/2) must persist — the last-viewed branch wins',
    ).toHaveText('1/2', { timeout: 30000 });

    // Messages never vanished across the whole journey.
    await messagesAreMonotonic(chat, messagesBefore);

    await testInfo.attach('diagnostics', {
      body: JSON.stringify({ consoleErrors }, null, 2),
      contentType: 'application/json',
    });
  });
});
