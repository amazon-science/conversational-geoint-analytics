import type { APIRequestContext } from '@playwright/test';

/**
 * Single source of truth for the environment's auth surface.
 *
 * The suite is unified: every spec runs the same assertions in every
 * environment, parameterized on the active IdP. No spec reads
 * process.env.AUTH_PROVIDER / SEED_SESSION directly — resolve the IdP via
 * resolveIdp() and shape assertions with idpProfile().
 */

export type Idp = 'keycloak' | 'cognito';

export const baseUrl =
  process.env.PLAYWRIGHT_BASE_URL ||
  process.env.FANGORN_GATEWAY_URL ||
  'http://localhost:3000';

let cached: Idp | undefined;

/**
 * Resolve the active IdP once per worker.
 *
 * AUTH_PROVIDER acts as an explicit debug override; otherwise the IdP is
 * detected from GET /api/auth/providers, which runs server-side and reads
 * the pod's env at request time — the authoritative runtime source.
 */
export async function resolveIdp(request: APIRequestContext): Promise<Idp> {
  if (cached) return cached;
  const override = process.env.AUTH_PROVIDER;
  if (override === 'cognito' || override === 'keycloak') {
    cached = override;
    return cached;
  }
  const resp = await request.get(`${baseUrl}/api/auth/providers`);
  if (!resp.ok()) {
    throw new Error(
      `IdP detection failed: GET /api/auth/providers → ${resp.status()}`,
    );
  }
  const data = await resp.json();
  const ids: string[] = (data.providers ?? []).map(
    (p: { id: string }) => p.id,
  );
  cached = ids.includes('cognito') ? 'cognito' : 'keycloak';
  return cached;
}

export interface IdpProfile {
  idp: Idp;
  /**
   * Sign-in endpoint path the client must hit for this provider. Better-Auth
   * 1.7 serves every provider, OIDC ones included, at /sign-in/social.
   */
  signInPath: string;
  /** JSON body that initiates sign-in via POST {signInPath}. */
  signInBody: Record<string, string>;
  /** Callback probe with a bogus code — must fail cleanly, not with a DB error. */
  callbackProbe: string;
  /**
   * URLs belonging to the IdP itself. Keycloak matches realm pages ONLY —
   * deliberately NOT `/auth/`, which would also match the app's own
   * /api/auth/callback/keycloak and /auth/error pages.
   */
  idpUrlRe: RegExp;
}

/**
 * Cognito's hosted UI, plus — where the pool federates through SAML — the
 * external IdP's login pages, from E2E_SAML_IDP_URL_PATTERN (a regex source;
 * unset where the pool has no SAML provider).
 */
function cognitoIdpUrlRe(): RegExp {
  const samlIdp = process.env.E2E_SAML_IDP_URL_PATTERN;
  return new RegExp(
    samlIdp ? `amazoncognito\\.com|${samlIdp}` : 'amazoncognito\\.com',
  );
}

/** Per-IdP shape of the auth surface, so specs parameterize instead of skipping. */
export function idpProfile(idp: Idp): IdpProfile {
  return idp === 'cognito'
    ? {
        idp,
        signInPath: '/api/auth/sign-in/social',
        signInBody: { provider: 'cognito' },
        callbackProbe: '/api/auth/callback/cognito?code=fake&state=fake',
        idpUrlRe: cognitoIdpUrlRe(),
      }
    : {
        idp,
        signInPath: '/api/auth/sign-in/social',
        signInBody: { provider: 'keycloak' },
        callbackProbe: '/api/auth/callback/keycloak?code=fake&state=fake',
        idpUrlRe: /\/realms\//,
      };
}

/** The "other" provider's URL signature — for asserting the wrong IdP did NOT appear. */
export function wrongIdpUrlRe(idp: Idp): RegExp {
  return idpProfile(idp === 'cognito' ? 'keycloak' : 'cognito').idpUrlRe;
}

export const emptyStorageState = { cookies: [], origins: [] };
