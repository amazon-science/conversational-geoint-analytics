import type { Browser, BrowserContext, Page } from '@playwright/test';
import { baseUrl } from './_env';

/**
 * Test-seed session minting, shared by auth.setup.ts (the platform-admin
 * session every spec runs as) and specs that need a second, non-admin user in
 * the browser — a workspace viewer or member.
 *
 * Default matches the local cluster's committed dev value
 * (packages/infrastructure/clusters/local/values.yaml →
 * ui.env.TEST_SEED_SECRET) so `npm run test:e2e` against `make dev` needs no
 * extra setup. Review and integ read it from the fangorn-test-seed-secret
 * Secret in fangorn-platform — export TEST_SEED_SECRET from there (CI does).
 */
const LOCAL_DEV_SEED_SECRET =
  'fangorn-dev-test-seed-secret-do-not-use-in-production!';

/** What `/api/auth/test-seed` returns on success. */
export interface SeededSession {
  userId: string;
  role: string;
  sessionToken: string;
  cookieName: string;
  expiresAt: string;
}

/**
 * The seeded analyst: test-seed derives the email from the role
 * (`e2e-<role>@fangorn.test`) and holds no platform role for anything but
 * `admin`, so this user is an ordinary user who only gets into a workspace by
 * being added to it.
 */
export const ANALYST_EMAIL = 'e2e-analyst@fangorn.test';

/**
 * Mint a session via the test-seed route. Retries 5xx — the pod may still be
 * initializing env vars from ExternalSecrets — and turns the known failure
 * statuses into actionable errors.
 */
export async function seedSession(
  role: string,
  accessToken: string | null = null,
): Promise<SeededSession> {
  const seedSecret = process.env.TEST_SEED_SECRET || LOCAL_DEV_SEED_SECRET;
  let resp: Response | null = null;
  for (let attempt = 0; attempt < 3; attempt++) {
    if (attempt > 0) await new Promise((r) => setTimeout(r, 5000));
    resp = await fetch(`${baseUrl}/api/auth/test-seed`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-test-seed-secret': seedSecret,
      },
      body: JSON.stringify({ role, accessToken }),
    });
    if (resp.ok || resp.status < 500) break;
  }

  if (resp!.status === 404) {
    throw new Error(
      'test-seed endpoint is disabled (404). Seed is the only session ' +
        'strategy — set ENABLE_TEST_SEED=true (or FANGORN_LOCAL_DEV=true ' +
        'locally) on the UI deployment.',
    );
  }
  if (resp!.status === 401) {
    throw new Error(
      'test-seed endpoint rejected the seed secret (401). Export ' +
        'TEST_SEED_SECRET matching the UI deployment: key TEST_SEED_SECRET of ' +
        'the fangorn-test-seed-secret Secret in fangorn-platform (review/integ), ' +
        'or ui.env.TEST_SEED_SECRET in clusters/local/values.yaml (local).',
    );
  }
  if (!resp!.ok) {
    const body = await resp!.text().catch(() => '');
    throw new Error(`test-seed endpoint failed (${resp!.status}): ${body}`);
  }

  const data = await resp!.json();
  if (!data.success) {
    throw new Error(`test-seed returned failure: ${JSON.stringify(data)}`);
  }
  return data as SeededSession;
}

/**
 * Put a seeded session's cookie into a browser context, clearing the stale
 * session-data cache cookie so the context resolves the new user.
 */
export async function injectSession(
  context: BrowserContext,
  session: SeededSession,
): Promise<void> {
  const url = new URL(baseUrl);
  const isSecure = url.protocol === 'https:';
  const dataCookieName = isSecure
    ? '__Secure-fangorn_session_data'
    : 'fangorn_session_data';

  await context.clearCookies({ name: dataCookieName });
  await context.addCookies([
    {
      name: session.cookieName,
      value: session.sessionToken,
      domain: url.hostname,
      path: '/',
      httpOnly: true,
      secure: isSecure,
      sameSite: 'Lax',
      expires: Math.floor(new Date(session.expiresAt).getTime() / 1000),
    },
  ]);
}

/**
 * A fresh browser context signed in as the seeded analyst — a non-admin user
 * with no membership until a test adds them. Close it when done.
 */
export async function analystContext(
  browser: Browser,
): Promise<{ context: BrowserContext; session: SeededSession }> {
  const session = await seedSession('analyst');
  const context = await browser.newContext({
    storageState: { cookies: [], origins: [] },
  });
  await injectSession(context, session);
  return { context, session };
}

/**
 * A Warden bearer token for the page's signed-in user. A `system` read token
 * suffices for workspace and member management: those routes authorize on the
 * caller's stored workspace role, not on token scopes.
 */
export async function wardenToken(page: Page): Promise<string> {
  const resp = await page.request.post('/warden/api/v1/token/sessions', {
    data: { workspace_id: 'system', scope: ['read'] },
  });
  if (!resp.ok()) {
    throw new Error(`token exchange failed (${resp.status()}): ${await resp.text()}`);
  }
  return ((await resp.json()) as { access_token: string }).access_token;
}

/** One row of `GET /workspaces/{id}/members`. */
export interface MemberRow {
  user_id: string;
  role: string;
  email?: string | null;
  name?: string | null;
}

/** The workspace's member roster, read straight from Warden as the page's user. */
export async function listMembers(page: Page, workspaceId: string): Promise<MemberRow[]> {
  const token = await wardenToken(page);
  const resp = await page.request.get(`/warden/api/v1/workspaces/${workspaceId}/members`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok()) {
    throw new Error(`list members failed (${resp.status()}): ${await resp.text()}`);
  }
  return ((await resp.json()) as { items: MemberRow[] }).items;
}

/** Add a member through Warden as the page's user (a workspace owner). */
export async function addMember(
  page: Page,
  workspaceId: string,
  userId: string,
  role: 'member' | 'viewer',
): Promise<void> {
  const token = await wardenToken(page);
  const resp = await page.request.post(`/warden/api/v1/workspaces/${workspaceId}/members`, {
    headers: { Authorization: `Bearer ${token}` },
    data: { user_id: userId, role },
  });
  if (!resp.ok()) {
    throw new Error(`add member failed (${resp.status()}): ${await resp.text()}`);
  }
}

/** The page's signed-in user, as Better Auth resolves the session cookie. */
export async function sessionUser(
  page: Page,
): Promise<{ id: string; email: string; name: string | null }> {
  const resp = await page.request.get('/api/auth/get-session');
  const data = (await resp.json().catch(() => null)) as {
    user?: { id: string; email: string; name?: string | null };
  } | null;
  if (!data?.user) {
    throw new Error(`no session user (${resp.status()}): ${JSON.stringify(data)}`);
  }
  return { id: data.user.id, email: data.user.email, name: data.user.name ?? null };
}

/** A workspace as Warden returns it to the page's user, or null once it's gone. */
export async function getWorkspace(
  page: Page,
  workspaceId: string,
): Promise<{ id: string; name: string; workspace_type: string } | null> {
  const token = await wardenToken(page);
  const resp = await page.request.get(`/warden/api/v1/workspaces/${workspaceId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  // Archived reads as not found (or not a member, once memberships go).
  if (resp.status() === 404 || resp.status() === 403) return null;
  if (!resp.ok()) {
    throw new Error(`get workspace failed (${resp.status()}): ${await resp.text()}`);
  }
  return resp.json();
}
