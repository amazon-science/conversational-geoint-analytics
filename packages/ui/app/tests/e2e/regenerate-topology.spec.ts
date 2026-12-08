import { test, expect, type Page } from '@playwright/test';
import {
  latestAssistantMessageId,
  openChatInput,
  openWorkspace,
  waitForAssistantAnswer,
} from './flows/_invariants';

/**
 * E2E coverage for #614 — regeneration reuses ONE request and creates
 * response SIBLINGS (never a duplicated user request).
 *
 * The bug: regenerating created a second copy of the user's request, so a
 * refresh showed the question twice. The fix resubmits the EXISTING request
 * id (`regenerate_request_id`); the server reuses it, and the new response
 * lands as a sibling of the old one under the same request.
 *
 * Test 1 (core topology — deterministic wire + persistence facts):
 *  - the regenerate submission carries `regenerate_request_id`;
 *  - exactly one request bubble before/during/after regeneration;
 *  - the persisted chat (via GET /chat/{id}) holds ONE request with the
 *    marker text and TWO response children under it;
 *  - a hard refresh shows no duplicate request.
 *
 * Test 2 (branch navigation UI): the branch counter renders "2/2" once the
 *  response has a sibling. Branch nav is keyed to RESPONSE siblings —
 *  message.tsx renders the counter/arrows on the AssistantMessage whose
 *  parent request has multiple response children (regeneration), while
 *  UserMessage keeps its counter for genuine REQUEST siblings (edits).
 */

const QUESTION = 'In one short sentence, what is a compass used for?';
const FOLLOW_UP =
  'In one short sentence e2e-614-marker, what is a sextant used for?';

interface ChatApiMessage {
  message_id: string;
  parent_id: string | null;
  kind: string;
  parts?: Array<{ part_kind: string; content?: string }>;
}

/** Run the shared journey: two turns, then regenerate the follow-up. */
async function runRegenerateJourney(page: Page) {
  const submissions: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (
      req.method() === 'POST' &&
      /\/entmoot\/api\/v1\/executions$/.test(req.url())
    ) {
      const body = req.postDataJSON() as { params?: Record<string, unknown> };
      if (body?.params) submissions.push(body.params);
    }
  });

  await openWorkspace(page);
  await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
  const chat = page.locator('[data-viewport-id="chat"]');
  const input = await openChatInput(page, 'chat');

  // Turn 1 — regeneration must fork a MID-conversation request (sibling
  // roots don't render branch UI), so seed one turn first.
  const assistantBeforeFirstTurn = await latestAssistantMessageId(page);
  await input.fill(QUESTION);
  await input.press('Enter');
  expect(
    (
      await waitForAssistantAnswer(page, {
        afterAssistantMessageId: assistantBeforeFirstTurn,
      })
    ).length,
  ).toBeGreaterThan(0);

  // Turn 2 — the request we regenerate, tagged with a unique marker.
  const assistantBeforeSecondTurn = await latestAssistantMessageId(page);
  await input.fill(FOLLOW_UP);
  await input.press('Enter');
  expect(
    (
      await waitForAssistantAnswer(page, {
        afterAssistantMessageId: assistantBeforeSecondTurn,
      })
    ).length,
  ).toBeGreaterThan(0);

  const markerBubbles = chat
    .locator('[data-message-id]')
    .filter({ hasText: 'e2e-614-marker' });
  await expect(markerBubbles).toHaveCount(1);

  // Regenerate the follow-up answer.
  const submissionsBefore = submissions.length;
  const assistantBeforeRegenerate = await latestAssistantMessageId(page);
  await page.locator('[data-testid="regenerate"]').last().scrollIntoViewIfNeeded();
  await page.locator('[data-testid="regenerate"]').last().click();
  await expect
    .poll(() => submissions.length, { timeout: 30_000 })
    .toBe(submissionsBefore + 1);

  // Let the regenerated answer stream and settle.
  await waitForAssistantAnswer(page, {
    afterAssistantMessageId: assistantBeforeRegenerate,
  });

  return { chat, submissions, markerBubbles };
}

test.describe('Regenerate topology (#614)', () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
  });

  test('regenerate reuses one request; siblings persist; refresh shows no duplicate', async ({
    page,
  }) => {
    // Three live agent turns + a reload.
    test.setTimeout(420_000);

    const { chat, submissions, markerBubbles } = await runRegenerateJourney(page);

    // Wire shape: the regenerate submission resubmits the existing request.
    const regen = submissions[submissions.length - 1];
    expect(
      regen.regenerate_request_id,
      'regenerate must resubmit the existing request id',
    ).toBeTruthy();
    const chatId = String(regen.session_id ?? '');
    expect(chatId, 'regenerate submission must carry the session id').toBeTruthy();

    // No optimistic duplicate rendered.
    await expect(markerBubbles).toHaveCount(1);

    // Hard refresh, capturing the app's OWN authenticated chat fetch — the
    // authoritative persisted topology (a raw page.request GET would 401:
    // entmoot wants the app's bearer token, not cookies).
    const chatFetch = page.waitForResponse(
      (r) =>
        r.request().method() === 'GET' &&
        r.url().includes(`/entmoot/api/v1/chat/${encodeURIComponent(chatId)}`),
      { timeout: 60_000 },
    );
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });

    // The remounted chat may show the conversation list — reopen if needed.
    const markerVisible = await chat
      .getByText('e2e-614-marker')
      .first()
      .isVisible({ timeout: 5_000 })
      .catch(() => false);
    if (!markerVisible) {
      await chat.getByText(QUESTION.slice(0, 30)).first().click();
    }

    const persisted = (await (await chatFetch).json()) as {
      messages?: ChatApiMessage[];
    };
    const messages = persisted.messages ?? [];
    const markerRequests = messages.filter(
      (m) =>
        m.kind === 'request' &&
        (m.parts ?? []).some((p) =>
          String(p.content ?? '').includes('e2e-614-marker'),
        ),
    );
    expect(
      markerRequests,
      'persisted chat must hold exactly ONE reused request',
    ).toHaveLength(1);
    const responseChildren = messages.filter(
      (m) =>
        m.kind === 'response' && m.parent_id === markerRequests[0].message_id,
    );
    expect(
      responseChildren.length,
      'the reused request must have TWO response siblings',
    ).toBe(2);

    // And the rendered transcript also shows exactly one request bubble.
    await expect(
      chat.locator('[data-message-id]').filter({ hasText: 'e2e-614-marker' }),
      'refresh must not reveal a duplicated request',
    ).toHaveCount(1, { timeout: 30_000 });
  });

  test('branch counter surfaces sibling responses after regenerate', async ({
    page,
  }) => {
    test.setTimeout(420_000);

    await runRegenerateJourney(page);

    // With two response siblings under one request, the analyst needs branch
    // navigation. This is the user-facing half of the #614 acceptance
    // ("sibling response topology"): the counter renders on the response
    // whose parent request has multiple response children.
    const counter = page.locator('[data-testid="branch-counter"]').last();
    await expect(
      counter,
      'branch counter must appear once the response has a sibling (#614 UI gap)',
    ).toBeVisible({ timeout: 60_000 });
    await expect(counter).toHaveText('2/2', { timeout: 60_000 });
  });
});
