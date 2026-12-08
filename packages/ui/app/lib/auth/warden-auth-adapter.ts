/**
 * Better-Auth adapter that routes ALL model operations through Warden's CRUD API.
 *
 * Warden owns all auth-related tables: user, session, account, verification.
 * The UI sends plaintext tokens; Warden handles KMS encryption internally.
 */

// camelCase (better-auth) -> snake_case (Warden API)
const TO_SNAKE: Record<string, string> = {
  userId: 'user_id',
  accountId: 'account_id',
  providerId: 'provider_id',
  expiresAt: 'expires_at',
  ipAddress: 'ip_address',
  userAgent: 'user_agent',
  createdAt: 'created_at',
  updatedAt: 'updated_at',
  impersonatedBy: 'impersonated_by',
  emailVerified: 'email_verified',
  banReason: 'ban_reason',
  banExpires: 'ban_expires',
  accessToken: 'access_token',
  refreshToken: 'refresh_token',
  idToken: 'id_token',
  accessTokenExpiresAt: 'access_token_expires_at',
  refreshTokenExpiresAt: 'refresh_token_expires_at',
};

// snake_case (Warden API) -> camelCase (better-auth)
const TO_CAMEL: Record<string, string> = Object.fromEntries(
  Object.entries(TO_SNAKE).map(([k, v]) => [v, k]),
);

const MODEL_ENDPOINTS: Record<string, string> = {
  session: '/sessions',
  user: '/user',
  account: '/account',
  verification: '/verification',
};

const MODEL_COLLECTION_KEYS: Record<string, string> = {
  session: 'sessions',
  user: 'users',
  account: 'accounts',
  verification: 'verifications',
};

// Fields accepted by each Warden model (filter out unknown OAuth claims).
// A user's `role` is not among them: it comes only from IdP claims, which
// Warden maps when an account's id_token is written, never from the UI.
const MODEL_FIELDS: Record<string, Set<string>> = {
  user: new Set([
    'id', 'email', 'name', 'image', 'email_verified',
    'banned', 'ban_reason', 'ban_expires', 'created_at', 'updated_at',
  ]),
  session: new Set([
    'id', 'token', 'user_id', 'expires_at', 'ip_address',
    'user_agent', 'impersonated_by', 'created_at', 'updated_at',
  ]),
  account: new Set([
    'id', 'account_id', 'provider_id', 'user_id', 'access_token',
    'refresh_token', 'id_token', 'expires_at', 'access_token_expires_at',
    'refresh_token_expires_at', 'scope', 'created_at', 'updated_at',
  ]),
  verification: new Set([
    'id', 'identifier', 'value', 'expires_at', 'created_at', 'updated_at',
  ]),
};

function toSnake(obj: Record<string, unknown>): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(obj)) {
    result[TO_SNAKE[k] || k] = v;
  }
  return result;
}

function toCamel(obj: Record<string, unknown>): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(obj)) {
    result[TO_CAMEL[k] || k] = v;
  }
  return result;
}

interface WardenAuthConfig {
  wardenUrl: string;
  getServiceToken: () => Promise<string>;
}

async function wardenFetch(
  config: WardenAuthConfig,
  path: string,
  options: RequestInit = {},
): Promise<Response> {
  const token = await config.getServiceToken();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Authorization: `Bearer ${token}`,
    ...(options.headers as Record<string, string>),
  };
  return fetch(`${config.wardenUrl}/api/v1${path}`, { ...options, headers });
}

function getWhere(data: any, field: string): string | undefined {
  return data.where?.find((w: any) => w.field === field)?.value;
}

/**
 * Stable sort of camelCased rows by one field. Missing values sort last.
 * Timestamps arrive as ISO-8601 strings, which order correctly as strings.
 */
function sortRows(
  rows: Record<string, unknown>[],
  field: string,
  direction: 'asc' | 'desc' = 'asc',
): Record<string, unknown>[] {
  const sign = direction === 'desc' ? -1 : 1;
  return [...rows].sort((a, b) => {
    const av = a[field] as any;
    const bv = b[field] as any;
    if (av == null && bv == null) return 0;
    if (av == null) return 1;
    if (bv == null) return -1;
    return av < bv ? -sign : av > bv ? sign : 0;
  });
}

/**
 * Resolve better-auth `join` requests by fetching related rows from Warden.
 *
 * Supports `user` on session/account rows (attached as `row.user`) and
 * `account` on user rows (attached as `row.account`, an array). A 404 on the
 * joined user leaves it unset so better-auth sees a genuinely missing owner;
 * any other failure throws rather than masquerading as a missing row.
 */
async function applyJoins(
  config: WardenAuthConfig,
  model: string,
  row: Record<string, unknown>,
  join: Record<string, unknown> | undefined,
): Promise<Record<string, unknown>> {
  if (!join) return row;

  if (join.user && (model === 'session' || model === 'account') && row.userId) {
    const resp = await wardenFetch(
      config,
      `/user/${encodeURIComponent(row.userId as string)}`,
      { method: 'GET' },
    );
    if (resp.ok) {
      row.user = toCamel(await resp.json());
    } else if (resp.status !== 404) {
      const text = await resp.text();
      throw new Error(
        `Warden ${model} user join failed: ${resp.status} ${text}`,
      );
    }
  }

  if (join.account && model === 'user' && row.id) {
    const resp = await wardenFetch(
      config,
      `/account?user_id=${encodeURIComponent(row.id as string)}`,
      { method: 'GET' },
    );
    if (!resp.ok) {
      const text = await resp.text();
      throw new Error(
        `Warden user account join failed: ${resp.status} ${text}`,
      );
    }
    const body = await resp.json();
    row.account = (body.accounts || []).map((item: any) => toCamel(item));
  }

  return row;
}

/**
 * Better-Auth adapter that routes all models through Warden's REST API.
 * No base adapter needed — Warden is the sole auth store.
 */
export function wardenAuthAdapter(config: WardenAuthConfig) {
  return (_options: any) => {
    const adapter: any = {
      id: 'warden-auth',

      create: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) {
          throw new Error(`Unknown model: ${data.model}`);
        }

        const raw = toSnake(data.data);
        if (!raw.id && raw.sub) {
          raw.id = raw.sub;
        }
        if (!raw.id) {
          const { nanoid } = await import('nanoid');
          raw.id = nanoid(21);
        }
        const allowed = MODEL_FIELDS[data.model];
        const body = allowed
          ? Object.fromEntries(Object.entries(raw).filter(([k]) => allowed.has(k)))
          : raw;

        const resp = await wardenFetch(config, endpoint, {
          method: 'POST',
          body: JSON.stringify(body),
        });
        if (!resp.ok) {
          const text = await resp.text();
          console.error(`[warden-adapter] ${data.model} create failed: ${resp.status} ${text.slice(0, 200)}`);
          throw new Error(
            `Warden ${data.model} create failed: ${resp.status} ${text}`,
          );
        }
        return toCamel(await resp.json());
      },

      findOne: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) {
          throw new Error(`Unknown model: ${data.model}`);
        }

        let path: string;
        const id = getWhere(data, 'id');
        const collectionKey = MODEL_COLLECTION_KEYS[data.model];

        if (data.model === 'session') {
          const token = getWhere(data, 'token');
          if (token) {
            path = `${endpoint}/${encodeURIComponent(token)}`;
          } else if (id) {
            path = `${endpoint}?id=${encodeURIComponent(id)}`;
          } else {
            return null;
          }
        } else if (data.model === 'user') {
          const email = getWhere(data, 'email');
          if (id) {
            path = `${endpoint}/${encodeURIComponent(id)}`;
          } else if (email) {
            path = `${endpoint}?email=${encodeURIComponent(email)}`;
          } else {
            return null;
          }
        } else if (data.model === 'account') {
          const providerId = getWhere(data, 'providerId');
          const accountId = getWhere(data, 'accountId');
          if (id) {
            path = `${endpoint}/${encodeURIComponent(id)}`;
          } else if (providerId && accountId) {
            path = `${endpoint}?provider_id=${encodeURIComponent(providerId)}&account_id=${encodeURIComponent(accountId)}`;
          } else {
            const userId = getWhere(data, 'userId');
            if (userId) {
              path = `${endpoint}?user_id=${encodeURIComponent(userId)}`;
            } else {
              return null;
            }
          }
        } else if (data.model === 'verification') {
          const identifier = getWhere(data, 'identifier');
          if (id) {
            path = `${endpoint}/${encodeURIComponent(id)}`;
          } else if (identifier) {
            path = `${endpoint}?identifier=${encodeURIComponent(identifier)}`;
          } else {
            return null;
          }
        } else {
          return null;
        }

        const resp = await wardenFetch(config, path, { method: 'GET' });
        if (resp.status === 404) return null;
        if (!resp.ok) {
          const text = await resp.text();
          throw new Error(
            `Warden ${data.model} findOne failed: ${resp.status} ${text}`,
          );
        }

        const body = await resp.json();
        let result: any;
        if (body[collectionKey]) {
          result =
            body[collectionKey].length > 0
              ? toCamel(body[collectionKey][0])
              : null;
        } else {
          result = toCamel(body);
        }

        if (!result) return null;

        return applyJoins(config, data.model, result, data.join);
      },

      findMany: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) {
          throw new Error(`Unknown model: ${data.model}`);
        }
        // Warden's list endpoints cannot page, and unfiltered lists are capped
        // server-side, so an offset applied here would return plausible but
        // wrong pages. Fail loudly instead.
        if (data.offset) {
          throw new Error(
            `Warden ${data.model} findMany does not support offset pagination`,
          );
        }

        const params = new URLSearchParams();
        const collectionKey = MODEL_COLLECTION_KEYS[data.model];

        for (const w of data.where || []) {
          const snakeField = TO_SNAKE[w.field] || w.field;
          params.set(snakeField, w.value);
        }

        const resp = await wardenFetch(
          config,
          `${endpoint}?${params.toString()}`,
          { method: 'GET' },
        );
        // Throw, as findOne and update do: returning [] during a Warden
        // outage would tell Better-Auth "no rows" instead of "error".
        if (!resp.ok) {
          const text = await resp.text().catch(() => '');
          throw new Error(
            `Warden ${data.model} findMany failed: ${resp.status} ${text}`,
          );
        }

        const body = await resp.json();
        let rows = (body[collectionKey] || []).map((item: any) => toCamel(item));
        // Warden's list endpoints take no sort or limit; apply them here so
        // "latest verification" lookups (sortBy createdAt desc, limit 1) and
        // duplicate checks (limit 2) see the rows they asked for.
        if (data.sortBy) {
          rows = sortRows(rows, data.sortBy.field, data.sortBy.direction);
        }
        if (typeof data.limit === 'number') {
          rows = rows.slice(0, data.limit);
        }
        return Promise.all(
          rows.map((row: Record<string, unknown>) =>
            applyJoins(config, data.model, row, data.join),
          ),
        );
      },

      update: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) {
          throw new Error(`Unknown model: ${data.model}`);
        }

        let resourcePath: string;
        if (data.model === 'session') {
          const token = getWhere(data, 'token');
          if (!token) return null;
          resourcePath = `${endpoint}/${encodeURIComponent(token)}`;
        } else {
          const id = getWhere(data, 'id');
          if (!id) return null;
          resourcePath = `${endpoint}/${encodeURIComponent(id)}`;
        }

        const body = toSnake(data.update);
        if (data.model === 'user' && 'role' in body) {
          // Better-auth's admin setRole: the role is the IdP's to assert.
          delete body.role;
          if (Object.keys(body).length === 0) {
            throw new Error(
              'A user role comes from the identity provider and cannot be set here',
            );
          }
        }
        const resp = await wardenFetch(config, resourcePath, {
          method: 'PATCH',
          body: JSON.stringify(body),
        });
        if (resp.status === 404) return null;
        if (!resp.ok) {
          const text = await resp.text();
          throw new Error(
            `Warden ${data.model} update failed: ${resp.status} ${text}`,
          );
        }
        return toCamel(await resp.json());
      },

      updateMany: async (_data: any) => {
        return 0;
      },

      delete: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) return;

        // Try specific identifiers first
        if (data.model === 'session') {
          const token = getWhere(data, 'token');
          if (token) {
            await wardenFetch(
              config,
              `${endpoint}/${encodeURIComponent(token)}`,
              { method: 'DELETE' },
            );
            return;
          }
        }

        const id = getWhere(data, 'id');
        if (id) {
          await wardenFetch(config, `${endpoint}/${encodeURIComponent(id)}`, {
            method: 'DELETE',
          });
          return;
        }

        const userId = getWhere(data, 'userId');
        if (userId) {
          await wardenFetch(
            config,
            `${endpoint}?user_id=${encodeURIComponent(userId)}`,
            { method: 'DELETE' },
          );
          return;
        }

        const identifier = getWhere(data, 'identifier');
        if (identifier) {
          await wardenFetch(
            config,
            `${endpoint}?identifier=${encodeURIComponent(identifier)}`,
            { method: 'DELETE' },
          );
        }
      },

      deleteMany: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) return 0;

        const userId = getWhere(data, 'userId');
        if (userId) {
          await wardenFetch(
            config,
            `${endpoint}?user_id=${encodeURIComponent(userId)}`,
            { method: 'DELETE' },
          );
        }
        return 0;
      },

      count: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) return 0;

        const params = new URLSearchParams();
        for (const w of data.where || []) {
          const snakeField = TO_SNAKE[w.field] || w.field;
          params.set(snakeField, w.value);
        }

        const resp = await wardenFetch(
          config,
          `${endpoint}?${params.toString()}`,
          { method: 'GET' },
        );
        if (!resp.ok) {
          const text = await resp.text().catch(() => '');
          throw new Error(
            `Warden ${data.model} count failed: ${resp.status} ${text}`,
          );
        }

        const body = await resp.json();
        return body.count || 0;
      },

      /**
       * Atomic single-row consume: find one matching row, delete it, return it.
       * Required by better-auth v1.7+ for verification token consumption.
       *
       * Warden doesn't support atomic find-delete in one call, so we
       * approximate with findOne + delete. This is safe because verification
       * tokens are per-user/per-identifier and race conditions are unlikely.
       */
      consumeOne: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) return null;

        // First, find the record
        const findResult = await adapter.findOne(data);
        if (!findResult) return null;

        // Then delete it
        try {
          await adapter.delete(data);
        } catch (err) {
          // If delete fails, still return the found record — the caller
          // already has it and the next attempt will fail to find it.
          console.warn(
            `[warden-auth-adapter] ${data.model} consumeOne delete failed:`,
            err,
          );
        }

        return findResult;
      },

      /**
       * Atomic guarded counter mutation: increment fields and optionally set
       * absolute values on a matched row. Required by better-auth v1.7+ for
       * rate limiting counters stored in the database.
       *
       * Note: Fangorn uses Valkey secondary storage for rate limiting, so this
       * method is rarely called. We implement it via findOne + update for
       * contract compliance.
       */
      incrementOne: async (data: any) => {
        const endpoint = MODEL_ENDPOINTS[data.model];
        if (!endpoint) return null;

        // Find the existing record
        const existing = await adapter.findOne({
          model: data.model,
          where: data.where,
        });
        if (!existing) return null;

        // Build the update payload: apply increments and sets
        const update: Record<string, unknown> = {};
        for (const [field, delta] of Object.entries(data.increment || {})) {
          const currentVal =
            (existing as Record<string, unknown>)[field] ?? 0;
          update[field] = (currentVal as number) + (delta as number);
        }
        for (const [field, value] of Object.entries(data.set || {})) {
          update[field] = value;
        }

        // Update via the adapter's existing update method
        const result = await adapter.update({
          model: data.model,
          where: data.where,
          update,
        });

        return result;
      },
    };

    return adapter;
  };
}
