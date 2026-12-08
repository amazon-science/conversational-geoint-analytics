/**
 * CONTRACT under test: lib/auth/service-token.ts
 *
 * Exports getServiceToken(): Promise<string> — obtains an OAuth
 * client_credentials access token for server-side calls to Warden.
 *
 * 1. Token endpoint resolution: WARDEN_SERVICE_TOKEN_URL wins; otherwise
 *    NEXT_PUBLIC_COGNITO_DOMAIN (trailing slash stripped) + '/oauth2/token';
 *    if neither is set — or client id/secret is missing — it throws a
 *    descriptive error and does NOT call fetch.
 * 2. Grant shape: POSTs application/x-www-form-urlencoded with
 *    grant_type=client_credentials.
 *    - Cognito endpoints (host contains '.amazoncognito.com'): Basic auth
 *      header of base64(clientId:clientSecret) and a scope parameter of
 *      fangorn-api/admin, read, write; client_id/client_secret NOT in body.
 *    - Non-Cognito endpoints (e.g. Keycloak): client_id/client_secret in
 *      body; no Authorization header.
 * 3. Success: resolves with access_token from the JSON response.
 * 4. Caching: the token is cached and reused until 60s before expiry
 *    (expires_in seconds from receipt); after that window a fresh token is
 *    fetched.
 * 5. Single-flight: concurrent callers during a refresh share one fetch.
 * 6. Errors: non-OK responses reject with an error containing the URL,
 *    status and body text; a failed refresh does not poison later calls
 *    (a subsequent call retries the fetch).
 */

import {
  describe,
  expect,
  it,
  jest,
  beforeEach,
  afterEach,
} from '@jest/globals';

const ENV_KEYS = [
  'WARDEN_SERVICE_TOKEN_URL',
  'NEXT_PUBLIC_COGNITO_DOMAIN',
  'WARDEN_SERVICE_CLIENT_ID',
  'WARDEN_SERVICE_CLIENT_SECRET',
] as const;

const savedEnv: Record<string, string | undefined> = {};

function tokenResponse(accessToken: string, expiresIn = 3600) {
  return {
    ok: true,
    status: 200,
    json: async () => ({ access_token: accessToken, expires_in: expiresIn }),
    text: async () => '',
  } as unknown as Response;
}

async function loadGetServiceToken(): Promise<() => Promise<string>> {
  // Fresh module instance per test so the module-level cache starts empty
  let mod: typeof import('@/lib/auth/service-token');
  await jest.isolateModulesAsync(async () => {
    mod = await import('@/lib/auth/service-token');
  });
  return mod!.getServiceToken;
}

describe('getServiceToken', () => {
  let fetchMock: jest.Mock;

  beforeEach(() => {
    jest.resetModules();
    for (const k of ENV_KEYS) {
      savedEnv[k] = process.env[k];
      delete process.env[k];
    }
    fetchMock = jest.fn();
    global.fetch = fetchMock as unknown as typeof fetch;
    jest.useFakeTimers();
  });

  afterEach(() => {
    for (const k of ENV_KEYS) {
      if (savedEnv[k] === undefined) delete process.env[k];
      else process.env[k] = savedEnv[k];
    }
    jest.useRealTimers();
  });

  describe('env validation', () => {
    it('throws without calling fetch when no token URL can be derived', async () => {
      process.env.WARDEN_SERVICE_CLIENT_ID = 'cid';
      process.env.WARDEN_SERVICE_CLIENT_SECRET = 'secret';
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).rejects.toThrow(
        /WARDEN_SERVICE_TOKEN_URL/,
      );
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('throws when client id or secret is missing', async () => {
      process.env.WARDEN_SERVICE_TOKEN_URL = 'https://kc.example.com/token';
      process.env.WARDEN_SERVICE_CLIENT_ID = 'cid';
      // secret missing
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).rejects.toThrow(
        /Missing required env for service token/,
      );
      expect(fetchMock).not.toHaveBeenCalled();
    });
  });

  describe('non-Cognito (Keycloak-style) endpoints', () => {
    beforeEach(() => {
      process.env.WARDEN_SERVICE_TOKEN_URL =
        'https://keycloak.example.com/realms/fangorn/protocol/openid-connect/token';
      process.env.WARDEN_SERVICE_CLIENT_ID = 'warden-svc';
      process.env.WARDEN_SERVICE_CLIENT_SECRET = 's3cret';
    });

    it('sends client credentials in the form body and resolves the access token', async () => {
      fetchMock.mockResolvedValue(tokenResponse('kc-token-1'));
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).resolves.toBe('kc-token-1');

      expect(fetchMock).toHaveBeenCalledTimes(1);
      const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toBe(
        'https://keycloak.example.com/realms/fangorn/protocol/openid-connect/token',
      );
      expect(init.method).toBe('POST');
      const headers = init.headers as Record<string, string>;
      expect(headers['Content-Type']).toBe(
        'application/x-www-form-urlencoded',
      );
      expect(headers['Authorization']).toBeUndefined();

      const body = init.body as URLSearchParams;
      expect(body.get('grant_type')).toBe('client_credentials');
      expect(body.get('client_id')).toBe('warden-svc');
      expect(body.get('client_secret')).toBe('s3cret');
      expect(body.get('scope')).toBeNull();
    });

    it('caches the token until 60s before expiry, then refreshes', async () => {
      fetchMock
        .mockResolvedValueOnce(tokenResponse('first', 120))
        .mockResolvedValueOnce(tokenResponse('second', 3600));
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).resolves.toBe('first');
      // Well inside the validity window (expiry-60s = 60s from now)
      jest.advanceTimersByTime(30_000);
      await expect(getServiceToken()).resolves.toBe('first');
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Cross into the 60s-before-expiry window -> refresh
      jest.advanceTimersByTime(31_000);
      await expect(getServiceToken()).resolves.toBe('second');
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it('deduplicates concurrent refreshes into one fetch', async () => {
      let resolveFetch!: (r: Response) => void;
      fetchMock.mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            resolveFetch = resolve;
          }),
      );
      const getServiceToken = await loadGetServiceToken();

      const p1 = getServiceToken();
      const p2 = getServiceToken();
      resolveFetch(tokenResponse('shared'));

      await expect(p1).resolves.toBe('shared');
      await expect(p2).resolves.toBe('shared');
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('rejects with URL, status, and body on non-OK responses, then retries on the next call', async () => {
      fetchMock
        .mockResolvedValueOnce({
          ok: false,
          status: 403,
          text: async () => 'forbidden by policy',
          json: async () => ({}),
        } as unknown as Response)
        .mockResolvedValueOnce(tokenResponse('recovered'));
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).rejects.toThrow(
        /keycloak\.example\.com.*403 forbidden by policy/,
      );

      // Failure must not leave a stale in-flight promise behind
      await expect(getServiceToken()).resolves.toBe('recovered');
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
  });

  describe('Cognito endpoints', () => {
    beforeEach(() => {
      process.env.WARDEN_SERVICE_CLIENT_ID = 'cog-client';
      process.env.WARDEN_SERVICE_CLIENT_SECRET = 'cog-secret';
    });

    it('derives the token URL from NEXT_PUBLIC_COGNITO_DOMAIN, stripping a trailing slash', async () => {
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN =
        'https://fangorn.auth.us-east-1.amazoncognito.com/';
      fetchMock.mockResolvedValue(tokenResponse('cog-token'));
      const getServiceToken = await loadGetServiceToken();

      await expect(getServiceToken()).resolves.toBe('cog-token');
      const [url] = fetchMock.mock.calls[0] as [string];
      expect(url).toBe(
        'https://fangorn.auth.us-east-1.amazoncognito.com/oauth2/token',
      );
    });

    it('uses Basic auth + scope for Cognito instead of body credentials', async () => {
      process.env.WARDEN_SERVICE_TOKEN_URL =
        'https://fangorn.auth.us-east-1.amazoncognito.com/oauth2/token';
      fetchMock.mockResolvedValue(tokenResponse('cog-token-2'));
      const getServiceToken = await loadGetServiceToken();

      await getServiceToken();

      const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      const headers = init.headers as Record<string, string>;
      const expectedBasic = Buffer.from('cog-client:cog-secret').toString(
        'base64',
      );
      expect(headers['Authorization']).toBe(`Basic ${expectedBasic}`);

      const body = init.body as URLSearchParams;
      expect(body.get('grant_type')).toBe('client_credentials');
      expect(body.get('scope')).toBe(
        'fangorn-api/admin fangorn-api/read fangorn-api/write',
      );
      expect(body.get('client_id')).toBeNull();
      expect(body.get('client_secret')).toBeNull();
    });

    it('WARDEN_SERVICE_TOKEN_URL takes precedence over the Cognito domain', async () => {
      process.env.NEXT_PUBLIC_COGNITO_DOMAIN =
        'https://fangorn.auth.us-east-1.amazoncognito.com';
      process.env.WARDEN_SERVICE_TOKEN_URL =
        'https://keycloak.example.com/token';
      fetchMock.mockResolvedValue(tokenResponse('explicit-url'));
      const getServiceToken = await loadGetServiceToken();

      await getServiceToken();
      const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toBe('https://keycloak.example.com/token');
      // Non-Cognito URL means body credentials, even though a Cognito domain exists
      const body = init.body as URLSearchParams;
      expect(body.get('client_id')).toBe('cog-client');
    });
  });
});
