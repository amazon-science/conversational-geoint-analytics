import { test, expect } from '@playwright/test';
import {
  cleanupWorkspace,
  clickIfPresent,
  enterWorkspace,
  openChatInput,
  seedWorkspaceLayout,
} from './flows/_invariants';

/**
 * E2E coverage for #491 — one queued follow-up submission survives the chat
 * viewport's lifecycle and releases exactly once.
 *
 * The queue lives in the message store keyed by chat id (not in the
 * component), so remounting/replacing the chat viewport must not lose it;
 * release is driven by the followed execution's terminal response_end.
 *
 * Journey:
 *  1. Start a long-running agent turn (live Bedrock execution).
 *  2. While it streams, submit a follow-up → it queues (badge "Queued",
 *     exactly one submission for this chat is accepted so far).
 *  3. Replace the chat viewport (switch to Explorer, then back to Chat) —
 *     a full unmount/remount of chat + input.
 *  4. Badge survives the remount.
 *  5. When the stream ends, the item releases EXACTLY once: exactly one
 *     additional POST /executions, and the follow-up appears as one bubble.
 */

const LONG_PROMPT =
  'Write a very detailed, numbered 40-step explanation of how lighthouses ' +
  'work. Elaborate every step in at least three sentences.';
const QUEUED_TEXT = 'One short sentence e2e-491-marker: what is a buoy?';

test.describe('Queued submission lifecycle (#491)', () => {
  let createdWorkspaceId: string | null = null;

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('queued message survives viewport remount and releases exactly once', async ({
    page,
  }) => {
    // Two chained live agent turns.
    test.setTimeout(420_000);

    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    // Count accepted execution submissions.
    let submissionCount = 0;
    page.on('request', (req) => {
      if (
        req.method() === 'POST' &&
        /\/entmoot\/api\/v1\/executions$/.test(req.url())
      ) {
        submissionCount += 1;
      }
    });

    // A single-chat layout, so the remount below replaces the only viewport.
    createdWorkspaceId = await enterWorkspace(page);
    expect(createdWorkspaceId, 'expected to be inside a workspace').toBeTruthy();
    await seedWorkspaceLayout(page, createdWorkspaceId!, {
      type: 'viewport',
      id: 'chat',
      viewport: 'chat',
    });
    await page.goto(`/workspace/${createdWorkspaceId}`);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');

    // --- Turn 1: long-running stream ---------------------------------------
    await input.fill(LONG_PROMPT);
    await input.press('Enter');
    const stopBtn = page.locator('button[aria-label="Stop generating"]').first();
    await expect(stopBtn).toBeVisible({ timeout: 120_000 });
    await expect.poll(() => submissionCount).toBe(1);

    // --- Queue a follow-up while streaming ----------------------------------
    await input.fill(QUEUED_TEXT);
    await input.press('Enter');
    const badge = page.getByText('Queued', { exact: true });
    await expect(badge, 'follow-up should queue while streaming').toBeVisible({
      timeout: 15_000,
    });
    // Queueing must NOT have submitted a second execution.
    expect(submissionCount).toBe(1);

    // --- Replace the chat viewport (unmount + remount) -----------------------
    // NOTE: data-viewport-id is the LAYOUT NODE id (which happens to be
    // "chat" in the preset) and survives a type switch — so the unmount is
    // asserted on the chat CONTENT (its textarea) disappearing, not the id.
    const chatNode = page.locator('[data-viewport-id="chat"]');
    const header = chatNode.locator('div[class*="group/header"]');
    const trigger = header.locator('button').first();

    const dropdown = page.locator('[role="menu"]');
    const switchType = async (label: string) => {
      await header.hover();
      await page.waitForTimeout(300);
      await trigger.click({ force: true });
      await expect(dropdown).toBeVisible({ timeout: 5_000 });
      await dropdown
        .locator(`[role="menuitem"]:has-text("${label}")`)
        .first()
        .click();
      await expect(dropdown).not.toBeVisible({ timeout: 5_000 });
    };

    await switchType('Explorer');
    await expect(
      chatNode.locator('textarea'),
      'chat content should unmount after switching to Explorer',
    ).toHaveCount(0, { timeout: 10_000 });

    await switchType('Chat');
    // The remounted chat viewport opens on the conversation LIST — reopen
    // the streaming conversation (top of the list), as a real analyst would.
    const conversation = chatNode
      .getByText('Write a very detailed, numbered 40-step')
      .first();
    await expect(conversation).toBeVisible({ timeout: 15_000 });
    await conversation.click();
    await expect(chatNode.locator('textarea').first()).toBeVisible({
      timeout: 15_000,
    });

    // --- Badge survived the remount ------------------------------------------
    // The remounted chat restores the active conversation (most recent with
    // messages) and its input re-reads the store-held queued item.
    await expect(
      page.getByText('Queued', { exact: true }),
      'queued badge must survive the chat viewport remount',
    ).toBeVisible({ timeout: 30_000 });
    expect(submissionCount, 'remount must not trigger a release').toBe(1);

    // --- Terminal release: exactly once ---------------------------------------
    // Don't wait out the 40-step essay — Stop it. Cancellation is a terminal
    // response_end and must release the queued item exactly once.
    // The stream may already have ended; either way it is terminal.
    await clickIfPresent(page.locator('button[aria-label="Stop generating"]').first());

    await expect
      .poll(() => submissionCount, {
        timeout: 120_000,
        message: 'queued item never released after the terminal event',
      })
      .toBe(2);

    // Badge cleared; the released follow-up renders as exactly one request.
    await expect(page.getByText('Queued', { exact: true })).toHaveCount(0, {
      timeout: 30_000,
    });
    const chat = page.locator('[data-viewport-id="chat"]');
    await expect(
      chat.locator('[data-message-id]').filter({ hasText: 'e2e-491-marker' }),
      'released follow-up must appear exactly once',
    ).toHaveCount(1, { timeout: 30_000 });

    // Give any duplicate-release bug a beat to surface, then re-assert.
    await page.waitForTimeout(3_000);
    expect(submissionCount, 'release must happen exactly once').toBe(2);

    // Stop the released turn too so we don't leave a stream running.
    await clickIfPresent(page.locator('button[aria-label="Stop generating"]').first());
  });
});
