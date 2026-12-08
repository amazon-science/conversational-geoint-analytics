/**
 * In-memory stand-in for Warden's auth CRUD API (`/api/v1/<collection>`), just
 * enough for wardenAuthAdapter to run a real better-auth sign-in against it.
 *
 * A row is addressed by `id`, or by `token` for sessions. A query string
 * filters on exact field equality and answers `{ <collection>: rows }`, the
 * shape Warden's list endpoints return.
 */

type Row = Record<string, unknown>;

const COLLECTIONS: Record<string, { listKey: string; key: string }> = {
  user: { listKey: 'users', key: 'id' },
  account: { listKey: 'accounts', key: 'id' },
  sessions: { listKey: 'sessions', key: 'token' },
  verification: { listKey: 'verifications', key: 'id' },
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

export function createFakeWarden(baseUrl: string) {
  const tables: Record<string, Row[]> = Object.fromEntries(
    Object.keys(COLLECTIONS).map((name) => [name, []]),
  );

  async function handle(url: URL, init: RequestInit = {}): Promise<Response> {
    const [name, key] = url.pathname
      .replace(/^\/api\/v1\//, '')
      .split('/')
      .map(decodeURIComponent);
    const collection = COLLECTIONS[name];
    if (!collection) return json({ detail: 'not found' }, 404);

    const rows = tables[name];
    const method = (init.method ?? 'GET').toUpperCase();
    const filters = [...url.searchParams.entries()];
    const matches = (row: Row) =>
      key !== undefined
        ? row[collection.key] === key
        : filters.every(([field, value]) => String(row[field]) === value);

    if (method === 'POST') {
      const row = { ...JSON.parse(String(init.body)) };
      rows.push(row);
      return json(row, 201);
    }
    if (method === 'DELETE') {
      tables[name] = rows.filter((row) => !matches(row));
      return new Response(null, { status: 204 });
    }

    const found = rows.filter(matches);
    if (method === 'PATCH') {
      if (found.length === 0) return json({ detail: 'not found' }, 404);
      Object.assign(found[0], JSON.parse(String(init.body)));
      return json(found[0]);
    }
    if (key !== undefined) {
      return found.length > 0 ? json(found[0]) : json({ detail: 'not found' }, 404);
    }
    return json({ [collection.listKey]: found });
  }

  return {
    tables,
    owns: (url: URL) => url.href.startsWith(`${baseUrl}/api/v1/`),
    handle,
  };
}
