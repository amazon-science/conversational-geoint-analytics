/**
 * CONTRACT under test: lib/auth/warden-auth-adapter.ts
 *
 * Exports wardenAuthAdapter({ wardenUrl, getServiceToken }) — a better-auth
 * adapter factory. Calling the returned function with better-auth options
 * yields an adapter (id 'warden-auth') whose CRUD methods route every model
 * (user, session, account, verification) through Warden's REST API at
 * `${wardenUrl}/api/v1<endpoint>`.
 *
 * Cross-cutting behavior:
 * - Every request carries `Authorization: Bearer <token from getServiceToken>`
 *   and `Content-Type: application/json`.
 * - Request bodies are converted camelCase -> snake_case (userId -> user_id,
 *   expiresAt -> expires_at, ...); response bodies are converted back
 *   snake_case -> camelCase. Unmapped keys pass through unchanged.
 *
 * create(data):
 * - POSTs to the model endpoint (/user, /sessions, /account, /verification).
 * - Unknown model -> throws `Unknown model: <model>`.
 * - id defaulting: keeps provided id; else uses `sub` claim as id; else
 *   generates a nanoid.
 * - Filters the body to fields Warden accepts per model (unknown OAuth
 *   claims are dropped).
 * - Non-OK response -> throws error containing model, status and body text.
 * - Returns the camelCased JSON response.
 *
 * findOne(data):
 * - Unknown model -> throws. Builds a model-specific lookup:
 *   session: by token (path segment) else id (?id=), else null;
 *   user: by id (path) else email (?email=), else null;
 *   account: by id, else providerId+accountId pair, else userId, else null;
 *   verification: by id, else identifier, else null.
 * - 404 -> null; other non-OK -> throws.
 * - Collection-shaped responses ({users: [...]}): first item camelCased, or
 *   null when empty. Object-shaped responses: camelCased directly.
 * - join.user on session/account: fetches /user/<userId> and attaches
 *   camelCased `user`; a 404 leaves `user` unset but still returns the row;
 *   any other failure throws.
 * - join.account on user: fetches /account?user_id=<id> and attaches the
 *   camelCased list as `account`; a failure throws.
 *
 * findMany(data): GETs endpoint with where clauses as snake_case query
 * params; returns camelCased items from the collection key, sorted by
 * `sortBy` and then capped at `limit` when given, with joins applied per row
 * as in findOne; a non-zero `offset` throws before any request (Warden cannot
 * page); a non-OK list response throws (as findOne/update do) so a Warden
 * outage is an error, not "no rows".
 *
 * update(data): PATCH to /sessions/<token> for sessions (null when no
 * token), /<endpoint>/<id> otherwise (null when no id). 404 -> null,
 * other non-OK -> throws, else camelCased JSON. Update payload is
 * snake_cased. A user's `role` is never sent (the IdP asserts it): it is
 * dropped from a user update, and an update of the role alone throws.
 *
 * updateMany: always resolves 0 (unsupported).
 *
 * delete(data): DELETE by session token, else by id, else bulk by
 * ?user_id=, else bulk by ?identifier=; no-op for unknown model or when no
 * identifying where clause exists.
 *
 * deleteMany(data): bulk DELETE by ?user_id= when present; resolves 0
 * always; no-op (still 0) for unknown model or missing userId.
 *
 * count(data): GET with where clauses as snake_case params; resolves
 * body.count, 0 when count is absent; a non-OK response throws.
 */

import {
  describe,
  expect,
  it,
  jest,
  beforeEach,
  afterEach,
} from '@jest/globals';

import { wardenAuthAdapter } from '@/lib/auth/warden-auth-adapter';

interface RecordedRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: Record<string, unknown> | undefined;
}

const requests: RecordedRequest[] = [];
let responseQueue: Array<{ status: number; body: unknown }> = [];

function queueResponse(body: unknown, status = 200) {
  responseQueue.push({ status, body });
}

const fetchMock = jest.fn(async (url: unknown, init?: unknown) => {
  const options = (init ?? {}) as RequestInit;
  requests.push({
    url: String(url),
    method: options.method ?? 'GET',
    headers: (options.headers ?? {}) as Record<string, string>,
    body: options.body
      ? (JSON.parse(options.body as string) as Record<string, unknown>)
      : undefined,
  });
  const next = responseQueue.shift() ?? { status: 200, body: {} };
  return {
    ok: next.status >= 200 && next.status < 300,
    status: next.status,
    json: async () => next.body,
    text: async () =>
      typeof next.body === 'string' ? next.body : JSON.stringify(next.body),
  } as Response;
});

const getServiceToken = jest.fn(async () => 'svc-token-123');

function makeAdapter() {
  return wardenAuthAdapter({
    wardenUrl: 'http://warden.test',
    getServiceToken,
  })({});
}

let errorSpy: ReturnType<typeof jest.spyOn>;

beforeEach(() => {
  requests.length = 0;
  responseQueue = [];
  fetchMock.mockClear();
  getServiceToken.mockClear();
  global.fetch = fetchMock as unknown as typeof fetch;
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  errorSpy.mockRestore();
});

describe('wardenAuthAdapter factory', () => {
  it('produces an adapter identified as warden-auth', () => {
    const adapter = makeAdapter();
    expect(adapter.id).toBe('warden-auth');
  });
});

describe('create', () => {
  it('POSTs snake_cased, field-filtered body to the model endpoint with auth headers', async () => {
    const adapter = makeAdapter();
    queueResponse({
      id: 's1',
      token: 'tok-1',
      user_id: 'u1',
      expires_at: '2026-01-01T00:00:00Z',
    });

    const result = await adapter.create({
      model: 'session',
      data: {
        id: 's1',
        token: 'tok-1',
        userId: 'u1',
        expiresAt: '2026-01-01T00:00:00Z',
        ipAddress: '10.0.0.1',
        bogusClaim: 'drop-me',
      },
    });

    expect(requests).toHaveLength(1);
    const req = requests[0];
    expect(req.url).toBe('http://warden.test/api/v1/sessions');
    expect(req.method).toBe('POST');
    expect(req.headers.Authorization).toBe('Bearer svc-token-123');
    expect(req.headers['Content-Type']).toBe('application/json');
    expect(req.body).toEqual({
      id: 's1',
      token: 'tok-1',
      user_id: 'u1',
      expires_at: '2026-01-01T00:00:00Z',
      ip_address: '10.0.0.1',
      // bogusClaim filtered out — not a Warden session field
    });

    // Response converted back to camelCase
    expect(result).toEqual({
      id: 's1',
      token: 'tok-1',
      userId: 'u1',
      expiresAt: '2026-01-01T00:00:00Z',
    });
  });

  it('uses the OIDC sub claim as id when no id is provided', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'sub-abc', email: 'a@b.c' });

    await adapter.create({
      model: 'user',
      data: { sub: 'sub-abc', email: 'a@b.c', emailVerified: true },
    });

    expect(requests[0].body).toEqual({
      id: 'sub-abc',
      email: 'a@b.c',
      email_verified: true,
      // `sub` itself is not a user field, so it is filtered out
    });
  });

  it('generates an id when neither id nor sub is present', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'whatever', identifier: 'x', value: 'y' });

    await adapter.create({
      model: 'verification',
      data: { identifier: 'x', value: 'y' },
    });

    const sentId = requests[0].body?.id;
    expect(typeof sentId).toBe('string');
    expect((sentId as string).length).toBeGreaterThan(0);
  });

  it('throws for an unknown model without touching the network', async () => {
    const adapter = makeAdapter();
    await expect(
      adapter.create({ model: 'passkey', data: {} }),
    ).rejects.toThrow('Unknown model: passkey');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('throws with status and body text when Warden rejects the create', async () => {
    const adapter = makeAdapter();
    queueResponse('boom detail', 500);

    await expect(
      adapter.create({ model: 'user', data: { id: 'u1', email: 'a@b.c' } }),
    ).rejects.toThrow('Warden user create failed: 500 boom detail');
    expect(errorSpy).toHaveBeenCalled();
  });
});

describe('findOne', () => {
  it('throws for an unknown model', async () => {
    const adapter = makeAdapter();
    await expect(
      adapter.findOne({ model: 'nope', where: [] }),
    ).rejects.toThrow('Unknown model: nope');
  });

  it('looks up a session by token as a path segment', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok/1', user_id: 'u1' });

    const result = await adapter.findOne({
      model: 'session',
      where: [{ field: 'token', value: 'tok/1' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/sessions/tok%2F1',
    );
    expect(requests[0].method).toBe('GET');
    expect(result).toEqual({ id: 's1', token: 'tok/1', userId: 'u1' });
  });

  it('looks up a session by id via query param when token is absent', async () => {
    const adapter = makeAdapter();
    queueResponse({ sessions: [{ id: 's1', user_id: 'u1' }] });

    const result = await adapter.findOne({
      model: 'session',
      where: [{ field: 'id', value: 's1' }],
    });

    expect(requests[0].url).toBe('http://warden.test/api/v1/sessions?id=s1');
    expect(result).toEqual({ id: 's1', userId: 'u1' });
  });

  it('returns null for a session lookup without token or id', async () => {
    const adapter = makeAdapter();
    const result = await adapter.findOne({ model: 'session', where: [] });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('prefers user lookup by id over email', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', email_verified: false });

    const result = await adapter.findOne({
      model: 'user',
      where: [
        { field: 'email', value: 'a@b.c' },
        { field: 'id', value: 'u1' },
      ],
    });

    expect(requests[0].url).toBe('http://warden.test/api/v1/user/u1');
    expect(result).toEqual({ id: 'u1', emailVerified: false });
  });

  it('looks up a user by email and unwraps the FIRST item of the collection response', async () => {
    const adapter = makeAdapter();
    // Multiple matches: findOne must take the first, not any other item.
    queueResponse({
      users: [
        { id: 'u1', email: 'a+b@c.d' },
        { id: 'u2', email: 'a+b@c.d' },
      ],
    });

    const result = await adapter.findOne({
      model: 'user',
      where: [{ field: 'email', value: 'a+b@c.d' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/user?email=a%2Bb%40c.d',
    );
    expect(result).toEqual({ id: 'u1', email: 'a+b@c.d' });
  });

  it('returns null when the collection response is empty', async () => {
    const adapter = makeAdapter();
    queueResponse({ users: [] });

    const result = await adapter.findOne({
      model: 'user',
      where: [{ field: 'email', value: 'a@b.c' }],
    });
    expect(result).toBeNull();
  });

  it('returns null for user lookup with neither id nor email', async () => {
    const adapter = makeAdapter();
    const result = await adapter.findOne({
      model: 'user',
      where: [{ field: 'name', value: 'X' }],
    });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('looks up an account by providerId + accountId pair', async () => {
    const adapter = makeAdapter();
    queueResponse({
      accounts: [{ id: 'a1', provider_id: 'cognito', account_id: 'ext-1' }],
    });

    const result = await adapter.findOne({
      model: 'account',
      where: [
        { field: 'providerId', value: 'cognito' },
        { field: 'accountId', value: 'ext-1' },
      ],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/account?provider_id=cognito&account_id=ext-1',
    );
    expect(result).toEqual({
      id: 'a1',
      providerId: 'cognito',
      accountId: 'ext-1',
    });
  });

  it('looks up an account by id when present', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'a1', user_id: 'u1' });

    const result = await adapter.findOne({
      model: 'account',
      where: [{ field: 'id', value: 'a1' }],
    });
    expect(requests[0].url).toBe('http://warden.test/api/v1/account/a1');
    expect(result).toEqual({ id: 'a1', userId: 'u1' });
  });

  it('falls back to account lookup by userId', async () => {
    const adapter = makeAdapter();
    queueResponse({ accounts: [{ id: 'a1', user_id: 'u1' }] });

    const result = await adapter.findOne({
      model: 'account',
      where: [{ field: 'userId', value: 'u1' }],
    });
    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/account?user_id=u1',
    );
    expect(result).toEqual({ id: 'a1', userId: 'u1' });
  });

  it('returns null for account lookup with no usable where fields', async () => {
    const adapter = makeAdapter();
    const result = await adapter.findOne({
      model: 'account',
      where: [{ field: 'providerId', value: 'cognito' }], // accountId missing
    });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('looks up a verification by identifier', async () => {
    const adapter = makeAdapter();
    queueResponse({ verifications: [{ id: 'v1', identifier: 'state-1' }] });

    const result = await adapter.findOne({
      model: 'verification',
      where: [{ field: 'identifier', value: 'state-1' }],
    });
    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/verification?identifier=state-1',
    );
    expect(result).toEqual({ id: 'v1', identifier: 'state-1' });
  });

  it('looks up a verification by id, and returns null with no usable fields', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'v1', value: 'xyz' });

    const byId = await adapter.findOne({
      model: 'verification',
      where: [{ field: 'id', value: 'v1' }],
    });
    expect(requests[0].url).toBe('http://warden.test/api/v1/verification/v1');
    expect(byId).toEqual({ id: 'v1', value: 'xyz' });

    const noKeys = await adapter.findOne({ model: 'verification', where: [] });
    expect(noKeys).toBeNull();
  });

  it('maps 404 to null and other errors to a thrown Error', async () => {
    const adapter = makeAdapter();

    queueResponse('not found', 404);
    const missing = await adapter.findOne({
      model: 'user',
      where: [{ field: 'id', value: 'ghost' }],
    });
    expect(missing).toBeNull();

    queueResponse('warden down', 503);
    await expect(
      adapter.findOne({
        model: 'user',
        where: [{ field: 'id', value: 'u1' }],
      }),
    ).rejects.toThrow('Warden user findOne failed: 503 warden down');
  });

  it('joins the user onto a session when requested', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok-1', user_id: 'u1' });
    queueResponse({ id: 'u1', email: 'a@b.c', email_verified: true });

    const result = await adapter.findOne({
      model: 'session',
      where: [{ field: 'token', value: 'tok-1' }],
      join: { user: true },
    });

    expect(requests).toHaveLength(2);
    expect(requests[1].url).toBe('http://warden.test/api/v1/user/u1');
    expect(result).toEqual({
      id: 's1',
      token: 'tok-1',
      userId: 'u1',
      user: { id: 'u1', email: 'a@b.c', emailVerified: true },
    });
  });

  it('still returns the session when the joined user fetch fails', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok-1', user_id: 'u1' });
    queueResponse('gone', 404);

    const result = await adapter.findOne({
      model: 'session',
      where: [{ field: 'token', value: 'tok-1' }],
      join: { user: true },
    });

    expect(result).toEqual({ id: 's1', token: 'tok-1', userId: 'u1' });
    expect(result.user).toBeUndefined();
  });

  it('does not fetch the user when no join is requested', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok-1', user_id: 'u1' });

    const result = await adapter.findOne({
      model: 'session',
      where: [{ field: 'token', value: 'tok-1' }],
    });

    expect(requests).toHaveLength(1);
    expect(result.user).toBeUndefined();
  });

  it('throws when the joined user fetch fails with a non-404 error', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok-1', user_id: 'u1' });
    queueResponse('warden down', 503);

    await expect(
      adapter.findOne({
        model: 'session',
        where: [{ field: 'token', value: 'tok-1' }],
        join: { user: true },
      }),
    ).rejects.toThrow('Warden session user join failed: 503 warden down');
  });

  it('joins accounts onto a user when requested', async () => {
    const adapter = makeAdapter();
    queueResponse({ users: [{ id: 'u1', email: 'a@b.c' }] });
    queueResponse({
      accounts: [{ id: 'a1', user_id: 'u1', provider_id: 'keycloak', account_id: 'sub-1' }],
    });

    const result = await adapter.findOne({
      model: 'user',
      where: [{ field: 'email', value: 'a@b.c' }],
      join: { account: true },
    });

    expect(requests[1].url).toBe('http://warden.test/api/v1/account?user_id=u1');
    expect(result).toEqual({
      id: 'u1',
      email: 'a@b.c',
      account: [
        { id: 'a1', userId: 'u1', providerId: 'keycloak', accountId: 'sub-1' },
      ],
    });
  });

  it('throws when the joined account fetch fails', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', email: 'a@b.c' });
    queueResponse('warden down', 503);

    await expect(
      adapter.findOne({
        model: 'user',
        where: [{ field: 'id', value: 'u1' }],
        join: { account: true },
      }),
    ).rejects.toThrow('Warden user account join failed: 503 warden down');
  });
});

describe('findMany', () => {
  it('throws for an unknown model', async () => {
    const adapter = makeAdapter();
    await expect(
      adapter.findMany({ model: 'nope', where: [] }),
    ).rejects.toThrow('Unknown model: nope');
  });

  it('translates where clauses to snake_case query params and camelCases results', async () => {
    const adapter = makeAdapter();
    queueResponse({
      sessions: [
        { id: 's1', user_id: 'u1', ip_address: '1.2.3.4' },
        { id: 's2', user_id: 'u1' },
      ],
    });

    const result = await adapter.findMany({
      model: 'session',
      where: [{ field: 'userId', value: 'u1' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/sessions?user_id=u1',
    );
    expect(result).toEqual([
      { id: 's1', userId: 'u1', ipAddress: '1.2.3.4' },
      { id: 's2', userId: 'u1' },
    ]);
  });

  it('throws when Warden errors instead of reporting no rows', async () => {
    const adapter = makeAdapter();
    queueResponse('oops', 500);

    await expect(
      adapter.findMany({ model: 'user', where: [] }),
    ).rejects.toThrow('Warden user findMany failed: 500');
  });

  it('returns [] when the collection key is missing from the body', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    const result = await adapter.findMany({ model: 'account', where: [] });
    expect(result).toEqual([]);
  });

  // better-auth's findAccountOwnerByKey: a result without `user` is treated
  // as an orphaned account and aborts the OAuth callback.
  it('joins the owning user onto accounts looked up by provider identity', async () => {
    const adapter = makeAdapter();
    queueResponse({
      accounts: [{ id: 'a1', user_id: 'u1', provider_id: 'keycloak', account_id: 'sub-1' }],
    });
    queueResponse({ id: 'u1', email: 'a@b.c' });

    const result = await adapter.findMany({
      model: 'account',
      where: [
        { field: 'providerId', value: 'keycloak' },
        { field: 'accountId', value: 'sub-1' },
      ],
      limit: 2,
      join: { user: true },
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/account?provider_id=keycloak&account_id=sub-1',
    );
    expect(requests[1].url).toBe('http://warden.test/api/v1/user/u1');
    expect(result).toEqual([
      {
        id: 'a1',
        userId: 'u1',
        providerId: 'keycloak',
        accountId: 'sub-1',
        user: { id: 'u1', email: 'a@b.c' },
      },
    ]);
  });

  it('leaves user unset when the joined user is not found', async () => {
    const adapter = makeAdapter();
    queueResponse({ accounts: [{ id: 'a1', user_id: 'u1' }] });
    queueResponse('gone', 404);

    const result = await adapter.findMany({
      model: 'account',
      where: [{ field: 'userId', value: 'u1' }],
      join: { user: true },
    });

    expect(result).toEqual([{ id: 'a1', userId: 'u1' }]);
  });

  it('throws when the joined user fetch fails with a non-404 error', async () => {
    const adapter = makeAdapter();
    queueResponse({ accounts: [{ id: 'a1', user_id: 'u1' }] });
    queueResponse('warden down', 503);

    await expect(
      adapter.findMany({
        model: 'account',
        where: [{ field: 'userId', value: 'u1' }],
        join: { user: true },
      }),
    ).rejects.toThrow('Warden account user join failed: 503 warden down');
  });

  it('caps results at limit and joins only the kept rows', async () => {
    const adapter = makeAdapter();
    queueResponse({
      accounts: [
        { id: 'a1', user_id: 'u1' },
        { id: 'a2', user_id: 'u2' },
        { id: 'a3', user_id: 'u3' },
      ],
    });
    queueResponse({ id: 'u1' });
    queueResponse({ id: 'u2' });

    const result = await adapter.findMany({
      model: 'account',
      where: [],
      limit: 2,
      join: { user: true },
    });

    expect(result.map((r: any) => r.id)).toEqual(['a1', 'a2']);
    expect(requests).toHaveLength(3);
    expect(requests.slice(1).map((r) => r.url)).toEqual([
      'http://warden.test/api/v1/user/u1',
      'http://warden.test/api/v1/user/u2',
    ]);
  });

  it('throws on offset pagination without touching the network', async () => {
    const adapter = makeAdapter();

    await expect(
      adapter.findMany({ model: 'user', where: [], limit: 10, offset: 10 }),
    ).rejects.toThrow('Warden user findMany does not support offset pagination');
    expect(requests).toHaveLength(0);
  });

  // better-auth's findVerificationValue: latest row for an identifier.
  it('sorts by sortBy before applying limit', async () => {
    const adapter = makeAdapter();
    queueResponse({
      verifications: [
        { id: 'v-old', identifier: 'state-1', created_at: '2026-09-29T10:00:00.000Z' },
        { id: 'v-new', identifier: 'state-1', created_at: '2026-09-29T12:00:00.000Z' },
        { id: 'v-mid', identifier: 'state-1', created_at: '2026-09-29T11:00:00.000Z' },
      ],
    });

    const result = await adapter.findMany({
      model: 'verification',
      where: [{ field: 'identifier', value: 'state-1' }],
      sortBy: { field: 'createdAt', direction: 'desc' },
      limit: 1,
    });

    expect(result.map((r: any) => r.id)).toEqual(['v-new']);
  });

  it('sorts ascending by default and puts missing values last', async () => {
    const adapter = makeAdapter();
    queueResponse({
      users: [
        { id: 'u-none' },
        { id: 'u-b', email: 'b@x.y' },
        { id: 'u-a', email: 'a@x.y' },
      ],
    });

    const result = await adapter.findMany({
      model: 'user',
      where: [],
      sortBy: { field: 'email' },
    });

    expect(result.map((r: any) => r.id)).toEqual(['u-a', 'u-b', 'u-none']);
  });

  it('does not fetch related rows when no join is requested', async () => {
    const adapter = makeAdapter();
    queueResponse({ accounts: [{ id: 'a1', user_id: 'u1' }] });

    const result = await adapter.findMany({
      model: 'account',
      where: [{ field: 'userId', value: 'u1' }],
    });

    expect(requests).toHaveLength(1);
    expect(result).toEqual([{ id: 'a1', userId: 'u1' }]);
  });
});

describe('update', () => {
  it('throws for an unknown model', async () => {
    const adapter = makeAdapter();
    await expect(
      adapter.update({ model: 'nope', where: [], update: {} }),
    ).rejects.toThrow('Unknown model: nope');
  });

  it('PATCHes a session by token with a snake_cased payload', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 's1', token: 'tok-1', expires_at: '2027-01-01' });

    const result = await adapter.update({
      model: 'session',
      where: [{ field: 'token', value: 'tok-1' }],
      update: { expiresAt: '2027-01-01' },
    });

    expect(requests[0].url).toBe('http://warden.test/api/v1/sessions/tok-1');
    expect(requests[0].method).toBe('PATCH');
    expect(requests[0].body).toEqual({ expires_at: '2027-01-01' });
    expect(result).toEqual({
      id: 's1',
      token: 'tok-1',
      expiresAt: '2027-01-01',
    });
  });

  it('returns null for a session update without a token', async () => {
    const adapter = makeAdapter();
    const result = await adapter.update({
      model: 'session',
      where: [{ field: 'id', value: 's1' }],
      update: { expiresAt: 'x' },
    });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('PATCHes non-session models by id and returns null when id is missing', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', ban_reason: 'spam' });

    const updated = await adapter.update({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
      update: { banReason: 'spam' },
    });
    expect(requests[0].url).toBe('http://warden.test/api/v1/user/u1');
    expect(requests[0].body).toEqual({ ban_reason: 'spam' });
    expect(updated).toEqual({ id: 'u1', banReason: 'spam' });

    const noId = await adapter.update({
      model: 'user',
      where: [{ field: 'email', value: 'a@b.c' }],
      update: { name: 'X' },
    });
    expect(noId).toBeNull();
    expect(requests).toHaveLength(1);
  });

  it('never sends a user role: dropped beside other fields', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', name: 'X', role: 'user' });

    await adapter.update({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
      update: { name: 'X', role: 'admin' },
    });

    expect(requests[0].body).toEqual({ name: 'X' });
  });

  it('refuses a role-only user update without a request', async () => {
    const adapter = makeAdapter();

    await expect(
      adapter.update({
        model: 'user',
        where: [{ field: 'id', value: 'u1' }],
        update: { role: 'admin' },
      }),
    ).rejects.toThrow('cannot be set here');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('never sends a user role on create', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', email: 'a@b.c', role: 'user' });

    await adapter.create({
      model: 'user',
      data: { id: 'u1', email: 'a@b.c', role: 'admin' },
    });

    expect(requests[0].body).toEqual({ id: 'u1', email: 'a@b.c' });
  });

  it('maps 404 to null and other failures to a thrown error', async () => {
    const adapter = makeAdapter();

    queueResponse('missing', 404);
    const gone = await adapter.update({
      model: 'user',
      where: [{ field: 'id', value: 'ghost' }],
      update: { name: 'X' },
    });
    expect(gone).toBeNull();

    queueResponse('bad', 500);
    await expect(
      adapter.update({
        model: 'user',
        where: [{ field: 'id', value: 'u1' }],
        update: { name: 'X' },
      }),
    ).rejects.toThrow('Warden user update failed: 500 bad');
  });
});

describe('updateMany', () => {
  it('is unsupported and resolves 0 without network calls', async () => {
    const adapter = makeAdapter();
    const result = await adapter.updateMany({
      model: 'session',
      where: [{ field: 'userId', value: 'u1' }],
      update: {},
    });
    expect(result).toBe(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('delete', () => {
  it('deletes a session by token', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    await adapter.delete({
      model: 'session',
      where: [
        { field: 'token', value: 'tok-1' },
        { field: 'id', value: 's1' },
      ],
    });

    expect(requests).toHaveLength(1);
    expect(requests[0].url).toBe('http://warden.test/api/v1/sessions/tok-1');
    expect(requests[0].method).toBe('DELETE');
  });

  it('deletes by id when no session token applies', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    await adapter.delete({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
    });

    expect(requests[0].url).toBe('http://warden.test/api/v1/user/u1');
    expect(requests[0].method).toBe('DELETE');
  });

  it('bulk-deletes by user_id query when only userId is given', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    await adapter.delete({
      model: 'session',
      where: [{ field: 'userId', value: 'u1' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/sessions?user_id=u1',
    );
    expect(requests[0].method).toBe('DELETE');
  });

  it('bulk-deletes verifications by identifier', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    await adapter.delete({
      model: 'verification',
      where: [{ field: 'identifier', value: 'state-1' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/verification?identifier=state-1',
    );
    expect(requests[0].method).toBe('DELETE');
  });

  it('is a no-op for unknown models or when nothing identifies the resource', async () => {
    const adapter = makeAdapter();

    await adapter.delete({ model: 'nope', where: [{ field: 'id', value: 'x' }] });
    await adapter.delete({ model: 'user', where: [{ field: 'email', value: 'a@b.c' }] });

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('deleteMany', () => {
  it('bulk-deletes by user_id and resolves 0', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    const result = await adapter.deleteMany({
      model: 'session',
      where: [{ field: 'userId', value: 'u1' }],
    });

    expect(result).toBe(0);
    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/sessions?user_id=u1',
    );
    expect(requests[0].method).toBe('DELETE');
  });

  it('resolves 0 without network calls for unknown model or missing userId', async () => {
    const adapter = makeAdapter();

    const unknown = await adapter.deleteMany({ model: 'nope', where: [] });
    const noUser = await adapter.deleteMany({
      model: 'session',
      where: [{ field: 'id', value: 's1' }],
    });

    expect(unknown).toBe(0);
    expect(noUser).toBe(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('count', () => {
  it('GETs with snake_cased filter params and resolves body.count', async () => {
    const adapter = makeAdapter();
    queueResponse({ count: 7 });

    const result = await adapter.count({
      model: 'session',
      where: [{ field: 'userId', value: 'u1' }],
    });

    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/sessions?user_id=u1',
    );
    expect(requests[0].method).toBe('GET');
    expect(result).toBe(7);
  });

  it('resolves 0 when count is absent from the body', async () => {
    const adapter = makeAdapter();
    queueResponse({});

    const result = await adapter.count({ model: 'user', where: [] });
    expect(result).toBe(0);
  });

  it('throws when Warden errors instead of reporting a zero count', async () => {
    const adapter = makeAdapter();
    queueResponse('down', 500);

    await expect(adapter.count({ model: 'user', where: [] })).rejects.toThrow(
      'Warden user count failed: 500',
    );
  });

  it('resolves 0 without network calls for an unknown model', async () => {
    const adapter = makeAdapter();
    const result = await adapter.count({ model: 'nope', where: [] });
    expect(result).toBe(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('consumeOne', () => {
  it('finds a record, deletes it, and returns it (atomic consume)', async () => {
    const adapter = makeAdapter();
    // findOne response (verification by identifier)
    queueResponse({
      verifications: [{ id: 'v1', identifier: 'state-abc', value: 'payload' }],
    });
    // delete response
    queueResponse({});

    const result = await adapter.consumeOne({
      model: 'verification',
      where: [{ field: 'identifier', value: 'state-abc' }],
    });

    expect(result).toEqual({
      id: 'v1',
      identifier: 'state-abc',
      value: 'payload',
    });
    // Should have called findOne (GET) then delete (DELETE)
    expect(requests).toHaveLength(2);
    expect(requests[0].method).toBe('GET');
    expect(requests[0].url).toBe(
      'http://warden.test/api/v1/verification?identifier=state-abc',
    );
    expect(requests[1].method).toBe('DELETE');
  });

  it('returns null when the record does not exist', async () => {
    const adapter = makeAdapter();
    queueResponse({ verifications: [] }); // empty collection

    const result = await adapter.consumeOne({
      model: 'verification',
      where: [{ field: 'identifier', value: 'ghost' }],
    });

    expect(result).toBeNull();
    // Only findOne called, no delete
    expect(requests).toHaveLength(1);
  });

  it('returns null for an unknown model', async () => {
    const adapter = makeAdapter();
    const result = await adapter.consumeOne({
      model: 'nope',
      where: [{ field: 'id', value: 'x' }],
    });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('still returns the record even if the delete response is non-OK', async () => {
    const adapter = makeAdapter();
    // findOne succeeds
    queueResponse({
      verifications: [{ id: 'v1', identifier: 'x', value: 'y' }],
    });
    // delete response is non-OK (but delete doesn't throw, it's fire-and-forget)
    queueResponse('server error', 500);

    const result = await adapter.consumeOne({
      model: 'verification',
      where: [{ field: 'identifier', value: 'x' }],
    });

    // Record is still returned even though delete got a 500
    expect(result).toEqual({ id: 'v1', identifier: 'x', value: 'y' });
    // Both findOne and delete were called
    expect(requests).toHaveLength(2);
    expect(requests[1].method).toBe('DELETE');
  });
});

describe('incrementOne', () => {
  it('finds a record, applies increments and sets, then updates it', async () => {
    const adapter = makeAdapter();
    // findOne response (rateLimit model would be internal, use session as proxy)
    queueResponse({ id: 'u1', email: 'a@b.c', name: 'Test' });
    // update response
    queueResponse({ id: 'u1', email: 'a@b.c', name: 'Updated' });

    const result = await adapter.incrementOne({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
      increment: {},
      set: { name: 'Updated' },
    });

    expect(result).toEqual({ id: 'u1', email: 'a@b.c', name: 'Updated' });
    expect(requests).toHaveLength(2);
    expect(requests[0].method).toBe('GET'); // findOne
    expect(requests[1].method).toBe('PATCH'); // update
  });

  it('returns null when the record does not exist', async () => {
    const adapter = makeAdapter();
    queueResponse({ users: [] }); // empty collection via email lookup

    const result = await adapter.incrementOne({
      model: 'user',
      where: [{ field: 'email', value: 'ghost@x.y' }],
      increment: {},
      set: { name: 'X' },
    });

    expect(result).toBeNull();
    expect(requests).toHaveLength(1); // only findOne
  });

  it('returns null for an unknown model', async () => {
    const adapter = makeAdapter();
    const result = await adapter.incrementOne({
      model: 'nope',
      where: [{ field: 'id', value: 'x' }],
      increment: {},
      set: {},
    });
    expect(result).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('sums increment deltas onto existing field values', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', email: 'a@b.c', loginCount: 4 });
    queueResponse({ id: 'u1', email: 'a@b.c', loginCount: 5 });

    await adapter.incrementOne({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
      increment: { loginCount: 1 },
      set: {},
    });

    expect(requests).toHaveLength(2);
    expect(requests[1].body).toMatchObject({ loginCount: 5 }); // 4 + 1
  });

  it('defaults missing fields to 0 before incrementing', async () => {
    const adapter = makeAdapter();
    queueResponse({ id: 'u1', email: 'a@b.c' }); // no loginCount field
    queueResponse({ id: 'u1', email: 'a@b.c', loginCount: 3 });

    await adapter.incrementOne({
      model: 'user',
      where: [{ field: 'id', value: 'u1' }],
      increment: { loginCount: 3 },
      set: {},
    });

    expect(requests).toHaveLength(2);
    expect(requests[1].body).toMatchObject({ loginCount: 3 }); // 0 + 3
  });
});
