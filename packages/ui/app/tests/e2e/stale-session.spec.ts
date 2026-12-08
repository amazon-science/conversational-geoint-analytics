import { test, expect, type BrowserContext } from '@playwright/test';
import { baseUrl, idpProfile, resolveIdp } from './_env';

/**
 * A session cookie that outlives its session must lead back to sign-in.
 *
 * A forged token stands in for a cookie signed with a rotated secret: it has
 * the cookie's name but no valid signature.
 */

const SESSION_TOKEN_RE = /^(__Secure-)?fangorn_session_token$/;
const FORGED_TOKEN = 'forged-session-token.stale-signature';

async function sessionTokenCookie(context: BrowserContext) {
  const cookies = await context.cookies(baseUrl);
  return cookies.find((c) => SESSION_TOKEN_RE.test(c.name));
}

async function forgeSessionToken(context: BrowserContext): Promise<string> {
  const seeded = await sessionTokenCookie(context);
  expect(seeded, 'seeded storageState carries a session cookie').toBeDefined();
  await context.addCookies([{ ...seeded!, value: FORGED_TOKEN }]);
  return seeded!.name;
}

test.describe('Stale session cookie', () => {
  test.use({ storageState: 'playwright/.auth/user.json' });

  for (const route of ['/', '/home']) {
    test(`${route} with a stale session cookie ends at sign-in with the cookie cleared`, async ({
      context,
      page,
      request,
    }) => {
      const profile = idpProfile(await resolveIdp(request));
      await forgeSessionToken(context);

      await page.goto(route);

      await page.waitForURL((url) => profile.idpUrlRe.test(url.href), {
        timeout: 30000,
      });
      expect(page.url()).not.toContain('/home');

      const remaining = await sessionTokenCookie(context);
      expect(remaining).toBeUndefined();
    });
  }
});
