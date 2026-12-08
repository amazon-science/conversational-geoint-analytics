/**
 * Service token (client_credentials grant) for server-side API calls to Warden.
 *
 * Provider-agnostic: requires WARDEN_SERVICE_TOKEN_URL to be set to the
 * correct OAuth token endpoint for the environment (Keycloak, Cognito, etc).
 *
 * Caches the token until 60s before expiry.
 */

let _token: string | null = null;
let _expiresAt = 0;
let _refreshPromise: Promise<string> | null = null;

export async function getServiceToken(): Promise<string> {
  const now = Date.now();
  if (_token && _expiresAt > now + 60_000) {
    return _token;
  }

  if (_refreshPromise) {
    return _refreshPromise;
  }

  _refreshPromise = fetchServiceToken();
  try {
    const token = await _refreshPromise;
    return token;
  } finally {
    _refreshPromise = null;
  }
}

async function fetchServiceToken(): Promise<string> {
  const tokenUrl =
    process.env.WARDEN_SERVICE_TOKEN_URL ||
    (process.env.NEXT_PUBLIC_COGNITO_DOMAIN
      ? `${process.env.NEXT_PUBLIC_COGNITO_DOMAIN.replace(/\/$/, '')}/oauth2/token`
      : undefined);
  const clientId = process.env.WARDEN_SERVICE_CLIENT_ID;
  const clientSecret = process.env.WARDEN_SERVICE_CLIENT_SECRET;

  if (!tokenUrl || !clientId || !clientSecret) {
    throw new Error(
      'Missing required env for service token: ' +
        'WARDEN_SERVICE_TOKEN_URL (or NEXT_PUBLIC_COGNITO_DOMAIN), WARDEN_SERVICE_CLIENT_ID, WARDEN_SERVICE_CLIENT_SECRET',
    );
  }

  const isCognito = tokenUrl.includes('.amazoncognito.com');
  const headers: Record<string, string> = {
    'Content-Type': 'application/x-www-form-urlencoded',
  };
  const body: Record<string, string> = {
    grant_type: 'client_credentials',
  };

  if (isCognito) {
    // Cognito requires Basic auth header for client_credentials grant
    const credentials = Buffer.from(`${clientId}:${clientSecret}`).toString(
      'base64',
    );
    headers['Authorization'] = `Basic ${credentials}`;
    body['scope'] = 'fangorn-api/admin fangorn-api/read fangorn-api/write';
  } else {
    body['client_id'] = clientId;
    body['client_secret'] = clientSecret;
  }

  const resp = await fetch(tokenUrl, {
    method: 'POST',
    headers,
    body: new URLSearchParams(body),
  });

  if (!resp.ok) {
    throw new Error(
      `Failed to get service token from ${tokenUrl}: ${resp.status} ${await resp.text()}`,
    );
  }

  const data = await resp.json();
  _token = data.access_token;
  _expiresAt = Date.now() + data.expires_in * 1000;
  return _token!;
}
