import { expect, test, type Page, type Locator } from '@playwright/test';
import { isOffApp } from '../_app-origin';
import { baseUrl } from '../_env';

/**
 * Shared UI-flow invariants.
 *
 * These encode the real agent <-> UI contract, so a flow test asserts "the app
 * stayed coherent" with deterministic DOM facts rather than judgment calls.
 * Each helper maps to a class of bug users actually hit:
 *
 *   - messagesAreMonotonic   -> "chat messages disappearing"
 *   - viewportNameMatches    -> "viewports being misnamed"
 *   - viewportsStable        -> "random new viewports being created"
 *   - mapRendered            -> "map plots not rendering" (DOM half only)
 *
 * Viewport labels are derived from type in the app
 * (packages/ui/core/src/types/viewport.ts: VIEWPORT_LABELS). Mirror the few we
 * use here; a mismatch between header text and the expected label means the
 * viewport's `type` was corrupted.
 */
export const VIEWPORT_LABELS: Record<string, string> = {
  chat: 'Chat',
  map: 'Map',
  explorer: 'Explorer',
  artifacts: 'Artifacts',
  plan: 'Plans',
  alerts: 'Alerts',
};

// A viewport rendering after workspace entry can take a while on a freshly
// (re)deployed review env: cold Next.js, MCP warmup, and the first-request auth
// handshake all land on the critical path, so 15s was too tight and produced
// hard failures on a slow-but-healthy cluster (the dominant UI-E2E flake). Give
// it a cold-start-realistic budget (a passing cold render was measured ~37s); a
// genuinely broken env still fails, just later.
export const VIEWPORT_READY_TIMEOUT_MS = 45000;

// Budget a single enterWorkspace() call needs: the /home render wait +
// mint + the viewport wait, with slack for the create round-trip. Specs that
// call enterWorkspace from a beforeEach MUST set at least this as their test
// timeout (via ENTER_WORKSPACE_TIMEOUT_MS below) — the project default is 60s
// (playwright.config.ts), which one slow cold entry can exceed.
const HOME_READY_TIMEOUT_MS = 30000;

// Per-test timeout a spec should configure when it enters a workspace in
// beforeEach, so one full cold entry fits with margin. We deliberately do NOT
// loop-and-remint inside enterWorkspace: Playwright's `retries: 2`
// (playwright.config.ts) already re-runs beforeEach — minting a *fresh*
// workspace — on each test-level retry, so a single degraded create is covered
// by the framework without inflating every test's budget or dead-coding an
// inner loop that can't fit the default 60s.
export const ENTER_WORKSPACE_TIMEOUT_MS =
  HOME_READY_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS + 30000; // 105s

/** What a rendered page shows once the app shell is up: /home's h1 or a viewport. */
const APP_SHELL_SELECTOR = 'h1, [data-viewport-id]';

/**
 * Wait for the app shell, failing at once if the browser leaves the app.
 *
 * A signed-in page never leaves the app's origin on its own. If it does, the
 * seeded session is gone (signed out server-side) and the app sent the browser
 * to the IdP: on a review slot that ends on Cognito's
 * `/error?error=redirect_mismatch` page, because CI never registers its
 * origin as a callback (it does not need to, the session is seeded). Waiting
 * out the selector timeout there only burns the job budget, so throw with the
 * real reason as soon as the navigation commits.
 *
 * @returns true once the shell renders, false if it does not within `timeout`.
 * @throws Error when the page navigates off the app's origin first.
 */
export async function waitForAppShell(page: Page, timeout: number): Promise<boolean> {
  const appOrigin = new URL(baseUrl).origin;
  const shell = page
    .waitForSelector(APP_SHELL_SELECTOR, { timeout })
    .then(() => 'shell' as const, () => 'timeout' as const);
  const leftApp = page
    .waitForURL(
      (url) => isOffApp(url, appOrigin),
      { timeout, waitUntil: 'commit' },
    )
    .then(() => 'left-app' as const, () => 'timeout' as const);
  const first = await Promise.race([shell, leftApp]);
  const outcome = first === 'timeout' ? await shell : first;
  if (outcome === 'left-app') {
    throw new Error(
      `Signed out: the page left the app for ${page.url()} while waiting for ` +
        'the app shell. The seeded session (playwright/.auth/user.json) is no ' +
        'longer valid server-side, so every test sharing it will fail the same ' +
        'way. Look for the first failing test: something signed the shared ' +
        'session out (any 401 runs the app\'s session-expired sign-out).',
    );
  }
  return outcome === 'shell';
}

/**
 * Enter a freshly-created workspace and wait until a viewport renders. Shared by
 * the flow helpers and the standalone specs (viewports/map-viewport/
 * members-viewport) so the cold-env timeout + the mint live in one place.
 *
 * Why always MINT a workspace instead of clicking an existing card: on the
 * shared review/merge-train cluster hundreds of workspaces accumulate (the
 * #587/#638 leak). Clicking "the first card" lands in an arbitrary one that the
 * seeded user often only has non-owner access to (so owner-gated UI like the
 * members "Add" button never renders → #638) or whose backend is slow/degraded
 * (so the viewport never appears → the all-retries-fail flake seen here). A
 * newly-created workspace is deterministic: owned by the seeded user, empty, and
 * isolated — which is also what the "tests must not depend on shared cluster
 * state" rule requires. The "Create workspace" button is always present in the
 * /home header (app/home/page.tsx), so this path is always available.
 *
 * After create+navigate the workspace can briefly read back "Workspace not
 * found" (read-after-create hasn't reached the warden replica the next request
 * hits) — a single reload clears that. A create that STILL yields no viewport
 * throws; recovery is a fresh workspace on the next test-level retry
 * (Playwright `retries: 2` re-runs the caller's beforeEach), not an inner loop.
 *
 * Returns the id of the workspace the test landed in (parsed from the URL), or
 * `null` if it couldn't be determined. Pass that id to {@link cleanupWorkspace}
 * in an `afterEach` so the workspace this test minted is archived rather than
 * left to accumulate on the shared cluster (the very #587/#638 leak that makes
 * these tests flaky). Every caller that mints one MUST clean it up.
 *
 * Callers that invoke this from a beforeEach MUST raise the test timeout to at
 * least {@link ENTER_WORKSPACE_TIMEOUT_MS} (e.g.
 * `test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS })`), or a
 * slow cold entry will blow the 60s project default.
 *
 * @param wsName base name for the workspace (a timestamp suffix keeps names
 *   distinct across test-level retries).
 */
export async function enterWorkspace(
  page: Page,
  wsName = 'Flow Test Workspace',
): Promise<string | null> {
  await page.goto('/home');
  // First load may auto-provision a workspace; allow generous time.
  if (!(await waitForAppShell(page, HOME_READY_TIMEOUT_MS))) {
    throw new Error(`/home did not render within ${HOME_READY_TIMEOUT_MS}ms. URL: ${page.url()}`);
  }

  // Already inside a workspace (auto-provisioned landing) — nothing to do.
  if ((await page.locator('[data-viewport-id]').count()) > 0) {
    return workspaceIdFromUrl(page);
  }

  // The header "Create workspace" button is always rendered (even with 0
  // cards), so minting is always possible.
  const createBtn = page.locator('button:has-text("Create workspace")');
  await createBtn.first().click();
  // Timestamped name so a test-level retry never collides with the prior try.
  await page.locator('#ws-name').fill(`${wsName} ${Date.now()}`);
  await page.locator('button[type="submit"]:has-text("Create")').click();

  if (await viewportAppears(page)) return workspaceIdFromUrl(page);

  // No viewport yet. A "Workspace not found" is read-after-create lag — one
  // reload usually clears it once the row has propagated to every replica.
  const body = await page.locator('body').innerText().catch(() => '');
  if (/workspace not found/i.test(body)) {
    await page.reload();
    if (await viewportAppears(page)) return workspaceIdFromUrl(page);
  }

  // Still nothing. Surface the id we DID mint (parsed from the URL even without
  // a rendered viewport) so the caller's afterEach can still archive it — a
  // failed entry must not leak the workspace it created (#587/#638). Then throw.
  const mintedId = workspaceIdFromUrl(page);
  throw new EnterWorkspaceError(
    `Viewport did not appear after workspace create. URL: ${page.url()}, ` +
      `Body: ${body.slice(0, 300)}`,
    mintedId,
  );
}

/** Wait up to the cold-env budget for a viewport to render; never throws. */
async function viewportAppears(page: Page): Promise<boolean> {
  const el = await page
    .waitForSelector('[data-viewport-id]', { timeout: VIEWPORT_READY_TIMEOUT_MS })
    .catch(() => null);
  return el !== null;
}

/** The workspace id from a `/workspace/<id>` URL, or null if not on one. */
function workspaceIdFromUrl(page: Page): string | null {
  return page.url().match(/workspace\/([^/?#]+)/)?.[1] ?? null;
}

/**
 * Thrown when {@link enterWorkspace} can't get a viewport to render. Carries the
 * id of the workspace it minted (if any) so a caller can still clean it up:
 * `catch (e) { if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId; throw e; }`
 */
export class EnterWorkspaceError extends Error {
  constructor(message: string, readonly workspaceId: string | null) {
    super(message);
    this.name = 'EnterWorkspaceError';
  }
}

/**
 * Archive a workspace a test minted, so it doesn't pile up on the shared
 * review/merge-train cluster (soft-delete via warden's
 * `DELETE /warden/api/v1/workspaces/{id}` — the seeded user owns anything it
 * just created, so it has manage permission). Call from `afterEach` with the id
 * {@link enterWorkspace} returned. Best-effort and never throws: a cleanup
 * failure must not fail an otherwise-green test, and `id === null` is a no-op.
 * A failure is still made visible — a console warning plus a `cleanup-failed`
 * annotation in the Playwright report — so a broken teardown can't silently
 * leak workspaces again.
 */
export async function cleanupWorkspace(page: Page, id: string | null): Promise<void> {
  if (!id) return;
  try {
    // Warden's workspace routes require `Authorization: Bearer`; the session
    // cookie alone is rejected. Exchange it for a `system` token — read scope
    // suffices, since DELETE authorizes on the caller's stored workspace role
    // (the seeded user owns what it created), not on token scopes.
    const tokenResp = await page.request.post('/warden/api/v1/token/sessions', {
      data: { workspace_id: 'system', scope: ['read'] },
    });
    if (!tokenResp.ok()) {
      reportCleanupFailure(id, `token exchange ${tokenResp.status()}`);
      return;
    }
    const { access_token } = (await tokenResp.json()) as { access_token: string };
    // The saved layout is keyed per workspace+user in Valkey and outlives the
    // warden soft-delete, so drop it first. This route authenticates on the
    // session cookie page.request shares with the browser context.
    await page.request.delete(`/api/workspace-state/${id}`);
    const resp = await page.request.delete(`/warden/api/v1/workspaces/${id}`, {
      headers: { Authorization: `Bearer ${access_token}` },
    });
    if (!resp.ok()) reportCleanupFailure(id, `DELETE ${resp.status()}`);
  } catch (e) {
    reportCleanupFailure(id, String(e));
  }
}

/** Surface a teardown failure without failing the test. */
function reportCleanupFailure(id: string, reason: string): void {
  const description = `workspace ${id} not archived: ${reason}`;
  console.warn(`cleanupWorkspace: ${description}`);
  test.info().annotations.push({ type: 'cleanup-failed', description });
}

/**
 * Make `layout` the layout a workspace restores on its next load.
 *
 * Workspace hydration reads the remote store (`/api/workspace-state`) first and
 * falls back to localStorage only when it is empty, and any page still open on
 * the workspace keeps persisting its current layout to both (debounced camera
 * saves, the 300ms remote PUT). So the seed must be written to the remote store
 * while no page is on the workspace: leave for /home, PUT, confirm the read-back,
 * and drop the localStorage copy so it cannot disagree.
 *
 * Callers navigate to `/workspace/{id}` afterwards and must pass the id to
 * {@link cleanupWorkspace}, which deletes the stored layout.
 */
export async function seedWorkspaceLayout(
  page: Page,
  workspaceId: string,
  layout: unknown,
): Promise<void> {
  await page.goto('/home');
  await page.waitForSelector('h1, [data-viewport-id]', { timeout: HOME_READY_TIMEOUT_MS });

  const put = await page.request.put(`/api/workspace-state/${workspaceId}`, {
    data: { layout_tree: layout, annotations: [], preset_name: null },
  });
  expect(put.status(), 'workspace-state PUT must persist the seeded layout').toBe(204);

  const stored = await (await page.request.get(`/api/workspace-state/${workspaceId}`)).json();
  expect(
    stored?.layout_tree,
    'workspace-state GET must return the seeded layout',
  ).toEqual(layout);

  await page.evaluate(
    (id) => window.localStorage.removeItem(`fangorn:workspace-state:${id}`),
    workspaceId,
  );
}

/**
 * Click an element that the app may remove on its own (a Stop button whose
 * stream can end at any moment). Returns `false` when the element is gone
 * before the click lands, `true` when clicked; a click that fails while the
 * element is still visible rethrows.
 */
export async function clickIfPresent(locator: Locator, timeout = 2_000): Promise<boolean> {
  try {
    await locator.click({ timeout });
    return true;
  } catch (error) {
    if (await locator.isVisible().catch(() => false)) throw error;
    return false;
  }
}

/**
 * @deprecated Prefer {@link enterWorkspace}. Thin alias kept so existing flow
 * specs keep working; it now returns the created workspace id too, so callers
 * can {@link cleanupWorkspace} it in an `afterEach` (it mints a workspace like
 * `enterWorkspace`, so it must be cleaned up the same way).
 */
export async function openWorkspace(page: Page): Promise<string | null> {
  return enterWorkspace(page);
}

/** Every rendered viewport's id (from `[data-viewport-id]`). */
export async function viewportIds(page: Page): Promise<string[]> {
  return page.locator('[data-viewport-id]').evaluateAll((els) =>
    els.map((el) => el.getAttribute('data-viewport-id') ?? '').filter(Boolean),
  );
}

/** Count of chat message bubbles currently on screen. */
async function messageCount(chat: Locator): Promise<number> {
  return chat.locator('[data-message-id]').count();
}

/**
 * Messages never vanish: the count after an interaction is >= the count before.
 * Catches "chat messages disappearing".
 *
 * Polls rather than sampling once: after a page reload the transcript hydrates
 * asynchronously (fetch persisted messages -> replayPersistedEvents -> rebuild
 * the active path), so an instantaneous count taken the moment reload resolves
 * races that hydration and reads 0 before the store is populated. Polling waits
 * for the durable transcript to render; the invariant is unchanged — it still
 * requires count >= before — it just stops sampling one tick too early. A
 * genuine data loss (messages never come back) still fails at the timeout.
 */
export async function messagesAreMonotonic(
  chat: Locator,
  before: number,
  timeout = 30_000,
): Promise<number> {
  await expect(async () => {
    const after = await messageCount(chat);
    expect(
      after,
      `chat messages disappeared: had ${before}, now ${after}`,
    ).toBeGreaterThanOrEqual(before);
  }).toPass({ timeout });
  return messageCount(chat);
}

export async function snapshotMessageCount(chat: Locator): Promise<number> {
  return messageCount(chat);
}

/**
 * A viewport's HEADER label matches the label its type should produce.
 * Catches "viewports being misnamed".
 *
 * Scoped to the header bar (`group/header` in viewport-shell.tsx), not the whole
 * `[data-viewport-id]` subtree — otherwise the label string appearing in the
 * viewport's CONTENT (e.g. a chat answer mentioning "Map") would satisfy the
 * assertion and mask a genuinely mislabeled header.
 */
export async function viewportNameMatches(
  page: Page,
  viewportId: string,
  type: keyof typeof VIEWPORT_LABELS,
): Promise<void> {
  const expected = VIEWPORT_LABELS[type];
  const header = page.locator(
    `[data-viewport-id="${viewportId}"] [class*="group/header"]`,
  );
  await expect(
    header,
    `viewport "${viewportId}" (${type}) header should show label "${expected}"`,
  ).toContainText(expected);
}

/**
 * The viewports we depend on are present. The workspace loads a preset (the
 * default analyst preset is chat + explorer + map + table) and the agent may
 * legitimately open more, so we assert the REQUIRED ones exist rather than an
 * exact set — an exact match would fight the preset, not catch a real bug.
 */
export async function viewportsPresent(
  page: Page,
  required: string[],
): Promise<void> {
  const actual = await viewportIds(page);
  for (const id of required) {
    expect(actual, `required viewport "${id}" is missing`).toContain(id);
  }
}

/**
 * No viewport that was present earlier has vanished, and no viewport appeared
 * that the agent did not legitimately open. `before` is the baseline ids;
 * `agentOpened` lists ids the agent was allowed to add this step (default none).
 * Catches "random new viewports being created" and disappearing viewports
 * without assuming a fixed layout.
 */
export async function viewportsStable(
  page: Page,
  before: string[],
  agentOpened: string[] = [],
): Promise<string[]> {
  const after = await viewportIds(page);
  for (const id of before) {
    expect(after, `viewport "${id}" disappeared`).toContain(id);
  }
  const allowed = new Set([...before, ...agentOpened]);
  const phantom = after.filter((id) => !allowed.has(id));
  expect(phantom, `phantom viewport(s) appeared: ${phantom.join(', ')}`).toEqual([]);
  return after;
}

/**
 * Get the agent chat input, opening a new chat first if needed.
 *
 * A fresh chat viewport renders in its LIST state (past conversations + a "New"
 * button) with NO input — the user must start a chat before typing. This mirrors
 * that real step: if the textarea isn't already present, click "New", then wait
 * for it. Returns the textarea locator, ready to fill.
 */
export async function openChatInput(page: Page, chatViewportId = 'chat') {
  const chat = page.locator(`[data-viewport-id="${chatViewportId}"]`);
  const textarea = chat.locator('textarea').first();

  if (!(await textarea.isVisible({ timeout: 2000 }).catch(() => false))) {
    await chat.getByRole('button', { name: 'New' }).first().click();
  }
  await textarea.waitFor({ state: 'visible', timeout: 15000 });
  return textarea;
}

/**
 * Text of the most recent assistant answer — what the agent actually "said".
 *
 * Targets `[data-message-content]` (the EventStream body) rather than the whole
 * `[data-message-id]` bubble, so it excludes the "Fangorn" sender label and the
 * copy/resubmit action buttons — which otherwise leak in as noise (e.g. the
 * answer reading as just "FANGORN").
 */
export async function latestAssistantText(page: Page): Promise<string> {
  const bodies = page.locator('[data-message-content]');
  const n = await bodies.count();
  if (n === 0) return '';
  return (await bodies.nth(n - 1).innerText()).trim();
}

/** Message id of the latest rendered assistant response, or null if none. */
export async function latestAssistantMessageId(page: Page): Promise<string | null> {
  const body = page.locator('[data-message-content]').last();
  if ((await body.count()) === 0) return null;
  return body.getAttribute('data-message-content');
}

interface AssistantWaitOptions {
  timeoutMs?: number;
  afterAssistantMessageId?: string | null;
}

/**
 * Wait for the latest assistant response to reach a terminal UI state.
 *
 * Text stability is not a completion signal: tool calls can leave the initial
 * planning text unchanged for several seconds while the response is still
 * streaming. The assistant action bar is rendered only after the per-chat
 * streaming state clears on a terminal server event, so its Copy button is the
 * authoritative user-visible completion signal. When a previous message id is
 * supplied, a different assistant response must render first; this prevents a
 * follow-up or regeneration from matching the prior turn's action bar.
 */
export async function waitForAssistantResponseComplete(
  page: Page,
  {
    timeoutMs = 120_000,
    afterAssistantMessageId,
  }: AssistantWaitOptions = {},
): Promise<void> {
  if (afterAssistantMessageId !== undefined) {
    await expect
      .poll(() => latestAssistantMessageId(page), {
        timeout: timeoutMs,
        message: 'agent never produced a new assistant response',
      })
      .not.toBe(afterAssistantMessageId);
  }

  const latestMessage = page
    .locator('[data-message-content]')
    .last()
    .locator('xpath=ancestor::*[@data-message-id][1]');
  await expect(
    latestMessage.locator('button[title="Copy"]'),
    'assistant response never reached a terminal state',
  ).toBeVisible({ timeout: timeoutMs });
}

/**
 * Wait for the agent's response to complete, then return its final text.
 *
 * The terminal action-bar signal prevents tool-call pauses from being mistaken
 * for a completed answer. A short text poll remains because React can commit
 * the terminal state and final content in adjacent renders.
 */
export async function waitForAssistantAnswer(
  page: Page,
  {
    timeoutMs = 120_000,
    minChars = 2,
    afterAssistantMessageId,
  }: AssistantWaitOptions & { minChars?: number } = {},
): Promise<string> {
  await waitForAssistantResponseComplete(page, {
    timeoutMs,
    afterAssistantMessageId,
  });
  await expect
    .poll(async () => (await latestAssistantText(page)).length, {
      timeout: timeoutMs,
      message: 'completed assistant response had no answer text',
    })
    .toBeGreaterThanOrEqual(minChars);
  return latestAssistantText(page);
}

/**
 * Whether the map's WebGL canvas is present with non-zero dimensions.
 *
 * This is a DOM fact only: it proves the map engine initialized, NOT that data
 * points are plotted (an empty basemap also has a non-zero canvas). Assert on
 * the map's layer count / `data-map-rendered-layer-count` for "data is drawn".
 */
export async function mapCanvasPresent(
  page: Page,
  mapViewportId = 'map',
): Promise<boolean> {
  const canvas = page.locator(`[data-viewport-id="${mapViewportId}"] canvas`).first();
  if (!(await canvas.isVisible().catch(() => false))) return false;
  const dims = await canvas
    .evaluate((el) => ({
      w: (el as HTMLCanvasElement).width,
      h: (el as HTMLCanvasElement).height,
    }))
    .catch(() => ({ w: 0, h: 0 }));
  return dims.w > 0 && dims.h > 0;
}

/**
 * The map viewport rendered a live canvas with non-zero dimensions.
 * Catches the DOM half of "map plots not rendering".
 *
 * NOTE: a non-zero canvas proves the map engine initialized, NOT that points
 * are visibly plotted. For "data is drawn", assert on the map's Layers control
 * and `data-map-rendered-layer-count` as `agent-opens-map.spec.ts` does.
 */
export async function mapRendered(page: Page, mapViewportId = 'map'): Promise<void> {
  const canvas = page.locator(`[data-viewport-id="${mapViewportId}"] canvas`).first();
  await expect(canvas, 'map canvas did not render').toBeVisible({ timeout: 15000 });
  const dims = await canvas.evaluate((el) => ({
    w: (el as HTMLCanvasElement).width,
    h: (el as HTMLCanvasElement).height,
  }));
  expect(dims.w, 'map canvas has zero width').toBeGreaterThan(0);
  expect(dims.h, 'map canvas has zero height').toBeGreaterThan(0);
}
