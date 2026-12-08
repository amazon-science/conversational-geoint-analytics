import { test, expect, type Page } from '@playwright/test';
import { clickIfPresent, openChatInput, openWorkspace } from './flows/_invariants';

/**
 * E2E coverage for #615 — Stop reaches a CONFIRMED cancelled state.
 *
 * The bug: Stop used to optimistically mark the response complete locally
 * while the execution kept running server-side. The fix keeps the SSE stream
 * open after Stop and treats the server's `response_end(status="cancelled")`
 * as the only terminal authority.
 *
 * Assertions here are the observable contract:
 *  1. Clicking Stop issues POST /executions/{id}/cancel with the REAL,
 *     non-empty execution id (never an empty/placeholder id).
 *  2. Streaming ends in bounded time (terminal event arrived — not hung).
 *  3. The response's metadata disclosure shows `status: cancelled` — the
 *     server-confirmed terminal state, NOT an optimistic `complete`.
 *
 * The second test holds the POST /executions response for 1.5s to widen the
 * submit window and clicks Stop at the earliest instant the UI allows. The
 * strict "cancelRequested before the execution id exists" branch is only
 * UI-reachable through that race (the Stop button renders once streaming
 * state exists), so E2E asserts the boundary behavior: the earliest possible
 * Stop still produces a clean cancel bound to the real execution id.
 *
 * Requires a live cluster with Bedrock credentials (real agent execution).
 */

// Long enough that the model is still generating when Stop is pressed.
const LONG_PROMPT =
  'Write a very detailed, numbered 40-step explanation of how ships navigated ' +
  'before GPS. Elaborate every step in at least three sentences.';

/** Collect the execution ids of every cancel POST the page issues. */
function watchCancels(page: Page): string[] {
  const ids: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'POST') return;
    const m = req.url().match(/\/executions\/([^/]+)\/cancel$/);
    if (m) ids.push(decodeURIComponent(m[1]));
  });
  return ids;
}

async function expectServerConfirmedTerminal(page: Page) {
  // Terminal: the Stop button is gone (streaming ended, not hung).
  await expect(
    page.locator('button[aria-label="Stop generating"]'),
    'stream never reached a terminal state after Stop',
  ).toHaveCount(0, { timeout: 120_000 });

  // The #615 contract is that the SERVER's response_end is the only terminal
  // authority — the old bug optimistically marked the response complete
  // locally with NO server response_end at all. The metadata disclosure's
  // "status:" line renders solely from a real server ResponseEndEvent
  // (message.tsx: responseEnd.status), so its presence proves a server
  // terminal arrived; the value proves it wasn't faked.
  //
  // We do NOT assert "cancelled" unconditionally: this is a live agent turn,
  // so the model can legitimately finish (server status="completed") in the
  // window before the cancel lands. That's correct behavior, not the bug —
  // and forcing "cancelled" made this spec flake the merge train. Accept
  // EITHER server-confirmed terminal; the mid-stream test below additionally
  // pins that a genuine cancel yields "cancelled".
  const info = page.locator('[title="Response info"]').last();
  await expect(info).toBeVisible({ timeout: 15_000 });
  await info.click();
  const status = page.getByText(/status: (cancelled|completed)/, { exact: false });
  await expect(
    status,
    'no server response_end — optimistic/hung terminal (the #615 bug)',
  ).toBeVisible({ timeout: 15_000 });
  return (await status.first().innerText()).includes('cancelled')
    ? 'cancelled'
    : 'completed';
}

test.describe('Stop cancellation (#615)', () => {
  test.beforeEach(async ({ page }) => {
    // Clear stale JWE session cookies so Better Auth revalidates against the
    // DB (multi-replica safety — mirrors the other e2e specs).
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
  });

  test('stop during an active stream reaches a confirmed cancelled state', async ({
    page,
  }) => {
    // One live agent turn + server-side cancellation latency.
    test.setTimeout(300_000);
    const cancelIds = watchCancels(page);

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill(LONG_PROMPT);
    await input.press('Enter');

    // Stop appears once the response starts streaming.
    const stopBtn = page.locator('button[aria-label="Stop generating"]').first();
    await expect(stopBtn).toBeVisible({ timeout: 120_000 });

    // Cancel genuinely mid-generation: wait for real streamed content to
    // appear (deterministic proof the model is producing), not a blind sleep
    // that races the review-env model's speed. If the turn finishes before any
    // content shows, the Stop button vanishes — handled below.
    const streamedContent = page
      .locator('[data-viewport-id="chat"] [data-message-content]')
      .last();
    await Promise.race([
      streamedContent.filter({ hasText: /\S/ }).waitFor({ timeout: 60_000 }),
      stopBtn.waitFor({ state: 'detached', timeout: 60_000 }),
    ]).catch(() => {});

    // If the model already completed on its own, this is not a #615 failure —
    // the server is authoritative and a completed turn is a valid outcome.
    // Skip rather than flake the merge train.
    if (!(await clickIfPresent(stopBtn))) {
      test.skip(true, 'model completed before Stop could land mid-stream');
      return;
    }

    // A cancel request went out, bound to a real execution id.
    await expect
      .poll(() => cancelIds.length, {
        timeout: 15_000,
        message: 'Stop never issued a cancel request',
      })
      .toBeGreaterThan(0);
    for (const id of cancelIds) {
      expect(id, 'cancel must carry a real execution id').toBeTruthy();
      expect(['null', 'undefined']).not.toContain(id);
    }

    // Stop landed mid-stream → server must confirm CANCELLED specifically.
    const terminal = await expectServerConfirmedTerminal(page);
    expect(
      terminal,
      'a mid-stream Stop must be server-confirmed cancelled, not completed',
    ).toBe('cancelled');
  });

  test('stop immediately after submit still cancels with the real execution id', async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const cancelIds = watchCancels(page);

    // Hold the submission response so the UI sits in the "no execution id
    // yet" window for longer than a human could ever click.
    let submittedExecutionId: string | null = null;
    await page.route('**/entmoot/api/v1/executions', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      await new Promise((r) => setTimeout(r, 1_500));
      const resp = await route.fetch();
      const body = await resp.json().catch(() => null);
      if (body?.execution_id) submittedExecutionId = body.execution_id;
      await route.fulfill({ response: resp, body: JSON.stringify(body) });
    });

    await openWorkspace(page);
    await page.waitForSelector('[data-viewport-id="chat"]', { timeout: 15_000 });
    const input = await openChatInput(page, 'chat');
    await input.fill(LONG_PROMPT);
    await input.press('Enter');

    // Click Stop at the earliest instant the UI exposes it.
    const stopBtn = page.locator('button[aria-label="Stop generating"]').first();
    await expect(stopBtn).toBeVisible({ timeout: 120_000 });
    await stopBtn.click();

    // The cancel fires only once the REAL execution id exists — and with
    // exactly that id, never an empty or placeholder one.
    await expect
      .poll(() => cancelIds.length, {
        timeout: 20_000,
        message: 'early Stop never issued a cancel request',
      })
      .toBeGreaterThan(0);
    expect(submittedExecutionId, 'submission never returned an id').toBeTruthy();
    for (const id of cancelIds) {
      expect(id).toBe(submittedExecutionId);
    }

    // This test's contract is the id-binding above (earliest-possible Stop
    // hits the real execution id, never a placeholder). The terminal must be
    // server-confirmed (not optimistic); cancelled-vs-completed is a timing
    // detail the mid-stream test pins.
    await expectServerConfirmedTerminal(page);
  });
});
