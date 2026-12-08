import { test, expect } from '@playwright/test';
import type { Page, Request } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
  VIEWPORT_READY_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * E2E guard for #797 — the Explorer's fetch must stay bounded.
 *
 * The regression this protects against is invisible to unit tests: they mock
 * the SDK client, so a caller that goes back to fetching every page still
 * passes every one of them. The defect only existed at the network layer.
 *
 * What happened: `listAllWorkspaceObjects()` followed `next_cursor` to
 * exhaustion, and because a full walk took longer than the poll interval, each
 * interval restarted it before it finished. Walks overlapped and compounded.
 * Measured on a 2,466-object workspace: 150 requests / ~20 MB in 241 s, 6
 * restarts, and 144 cursor fetches for only 24 distinct cursors — while the
 * list never rendered. It ran with the Explorer *closed*, because the chat
 * input (mounted for the whole session) shared the same query.
 *
 * The assertions here are deliberately independent of how many datasets the
 * workspace holds, so they hold on a freshly minted workspace in CI and on a
 * polluted one locally:
 *
 *  1. Entry pages ONCE. No request carries a `cursor=` — nothing walks pages
 *     on its own initiative; the next page is fetched only when the user
 *     scrolls to it.
 *  2. Search goes to the server as `query=`, never `q=`. FastAPI drops unknown
 *     params silently, so `q` left the route's `query` unset — its "no query"
 *     branch — and every search returned the newest N datasets instead. It
 *     failed by answering plausibly, which is why nothing caught it.
 *  3. Typing is debounced: a term costs one request per pause, not one per
 *     keystroke.
 *  4. Rows are windowed — the mounted row count stays bounded, so DOM cost
 *     stops tracking dataset count.
 */

/** Requests the Explorer makes for the object list (not search). */
const LIST_RE = /\/xylem\/api\/v1\/datasets\?/;
/** Requests the Explorer makes for server-side search. */
const SEARCH_RE = /\/xylem\/api\/v1\/datasets\/search\?/;

/**
 * Upper bound on list requests during entry + a short settle.
 *
 * Generous on purpose: the point is to catch page-walking (which produced 25
 * requests per poll at 2.4k objects and 125 at 12.4k), not to pin an exact
 * count that a legitimate extra refetch would break.
 */
const MAX_LIST_REQUESTS = 12;

/** Long enough to catch a poll or two, short enough to keep the spec quick. */
const OBSERVE_MS = 12_000;

/** The pinned Explorer pane (see beforeEach). */
const EXPLORER = '[data-viewport-id="table"]';

/**
 * Scoped to the pinned pane on purpose: the `analysis` preset that a fresh
 * workspace hydrates contains TWO explorer viewports (`table` and `explorer`),
 * so an unscoped placeholder lookup is ambiguous.
 */
function searchBox(page: Page) {
  return page.locator(`${EXPLORER} input[placeholder="Search workspace objects..."]`);
}

function urlsMatching(reqs: Request[], re: RegExp): string[] {
  return reqs.map((r) => r.url()).filter((u) => re.test(u));
}

test.describe('Explorer bounded fetch (#797)', () => {
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWPORT_READY_TIMEOUT_MS + OBSERVE_MS,
  });

  let createdWorkspaceId: string | null = null;
  let requests: Request[] = [];

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });

    await page.goto('/');
    await page.waitForSelector('h1, [data-viewport-id]', {
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });

    if ((await page.locator('[data-viewport-id]').count()) === 0) {
      try {
        createdWorkspaceId = await enterWorkspace(page, 'E2E Explorer Fetch');
      } catch (e) {
        if (e instanceof EnterWorkspaceError) createdWorkspaceId = e.workspaceId;
        throw e;
      }
    }

    // Pin the layout to a single Explorer so the spec never depends on a
    // persisted layout or on driving the viewport-type dropdown.
    const workspaceId = page.url().match(/workspace\/([^/?]+)/)?.[1];
    expect(workspaceId, 'expected to be inside a workspace').toBeTruthy();
    const baseUrl = page.url().split('/workspace')[0];
    const resp = await page.request.put(
      `${baseUrl}/api/workspace-state/${workspaceId}`,
      { data: { layout_tree: { type: 'viewport', id: 'table', viewport: 'explorer' } } },
    );
    if (!resp.ok()) {
      await page.request.delete(`${baseUrl}/api/workspace-state/${workspaceId}`);
    }

    // Record from before the reload so workspace entry itself is observed —
    // that is when the page-walk used to start.
    requests = [];
    page.on('request', (r) => requests.push(r));

    await page.reload();
    await expect(searchBox(page)).toBeVisible({
      timeout: VIEWPORT_READY_TIMEOUT_MS,
    });
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, createdWorkspaceId);
    createdWorkspaceId = null;
  });

  test('entering a workspace never walks the object pages', async ({ page }) => {
    // Sit on the workspace long enough for the poll to fire.
    await page.waitForTimeout(OBSERVE_MS);

    const listUrls = urlsMatching(requests, LIST_RE);
    const walked = listUrls.filter((u) => /[?&]cursor=/.test(u));

    expect(
      walked,
      'no list request may follow a cursor without the user scrolling — ' +
        'a page-walk here is the #797 request storm returning',
    ).toEqual([]);

    expect(
      listUrls.length,
      `list requests should stay bounded, got ${listUrls.length}: ` +
        `${listUrls.slice(0, 15).join(' | ')}`,
    ).toBeLessThanOrEqual(MAX_LIST_REQUESTS);

    // And it did fetch the list at all, so the assertions above are not
    // vacuously true against a broken page.
    expect(listUrls.length).toBeGreaterThan(0);
  });

  test('search queries the server as `query`, debounced', async ({ page }) => {
    const term = 'vessel';

    // Keystrokes inside the debounce window so the trailing edge collapses
    // them into one request.
    await searchBox(page).pressSequentially(term, { delay: 30 });

    await expect
      .poll(() => urlsMatching(requests, SEARCH_RE).length, {
        timeout: 15_000,
        message: 'expected the search box to reach the server',
      })
      .toBeGreaterThan(0);

    // Let any late debounce settle before counting.
    await page.waitForTimeout(1_500);
    const searchUrls = urlsMatching(requests, SEARCH_RE);

    // `q` is silently ignored by the route, so it must never appear on ANY
    // caller's search request.
    for (const url of searchUrls) {
      expect(url, `search must not send q=, got ${url}`).not.toMatch(/[?&]q=/);
    }

    // Two different callers hit this endpoint. Artifact hydration asks for a
    // structure/source slice with no term (the HTTP client drops empty params,
    // so it carries no `query=` — that is correct, it wants filters only).
    // The search box is the one that must carry a term.
    const userSearchUrls = searchUrls.filter(
      (u) => !/[?&]structure=/.test(u),
    );
    expect(
      userSearchUrls.length,
      'expected the search box to issue a term query',
    ).toBeGreaterThan(0);
    for (const url of userSearchUrls) {
      expect(url, `search must send query=, got ${url}`).toMatch(/[?&]query=/);
    }

    const terms = new Set(
      userSearchUrls.map(
        (u) => new URL(u).searchParams.get('query') ?? '',
      ),
    );
    expect(
      terms.has(term),
      `expected the full term "${term}" to be queried, saw ${Array.from(terms).join(',')}`,
    ).toBe(true);
    // Undebounced typing would produce a request per keystroke (5+ terms for
    // "vessel"). Allow one straggler for a slow CI worker.
    expect(
      terms.size,
      `typing should collapse into ~1 query, saw ${terms.size}: ${Array.from(terms).join(',')}`,
    ).toBeLessThanOrEqual(2);

    // Searching must not trigger a page-walk either.
    expect(
      urlsMatching(requests, LIST_RE).filter((u) => /[?&]cursor=/.test(u)),
    ).toEqual([]);
  });

  test('the row list is windowed, not fully mounted', async ({ page }) => {
    const explorer = page.locator(EXPLORER);
    await expect(explorer).toBeVisible();

    const rows = explorer.locator('[role="listitem"]');
    const rowCount = await rows.count();

    if (rowCount > 0) {
      // Windowed rows state their position, because the DOM no longer holds
      // the full set for a screen reader to count.
      const setSize = Number(await rows.first().getAttribute('aria-setsize'));
      expect(setSize, 'windowed rows must report the full set size').toBeGreaterThan(0);
      // The mounted count must not track the loaded count.
      expect(
        rowCount,
        `mounted rows (${rowCount}) should stay well under the loaded set (${setSize})`,
      ).toBeLessThanOrEqual(Math.max(40, Math.ceil(setSize / 2)));
    } else {
      // A fresh workspace has no objects — the empty state is the correct
      // rendering, and asserting it keeps this test meaningful everywhere
      // (the suite forbids skips).
      await expect(
        explorer.getByText('No objects in this workspace'),
      ).toBeVisible();
    }
  });
});
