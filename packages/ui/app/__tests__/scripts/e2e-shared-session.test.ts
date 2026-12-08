/**
 * Guards for the one seeded session every Playwright worker shares
 * (tests/e2e/auth.setup.ts → playwright/.auth/user.json).
 *
 * - isOffApp (tests/e2e/_app-origin.ts) is how waitForAppShell tells "the
 *   session is gone, the app sent us to the IdP" from a slow render, so a
 *   signed-out run fails in seconds instead of burning the job timeout.
 * - No spec may open "the first workspace card": /home lists the most recently
 *   accessed workspace first, which on a parallel run is the one another worker
 *   is archiving. Opening it ends in the app's session-expired sign-out, which
 *   deletes the shared session for every worker.
 */

import { readdirSync, readFileSync, statSync } from 'fs';
import { join } from 'path';
import { isOffApp } from '../../tests/e2e/_app-origin';

const APP = 'http://localhost:3000';
const E2E_DIR = join(__dirname, '../../tests/e2e');

function specFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return specFiles(path);
    return name.endsWith('.spec.ts') ? [path] : [];
  });
}

describe('isOffApp', () => {
  it.each([
    'https://fangorn-review24-auth.auth.us-west-2.amazoncognito.com/error?error=redirect_mismatch',
    'http://localhost:8080/realms/fangorn/protocol/openid-connect/auth',
    'https://localhost:3000/home',
  ])('flags %s as off the app', (href) => {
    expect(isOffApp(new URL(href), APP)).toBe(true);
  });

  it.each([
    'http://localhost:3000/home',
    'http://localhost:3000/?reauth=cognito',
    'about:blank',
    'chrome-error://chromewebdata/',
  ])('does not flag %s', (href) => {
    expect(isOffApp(new URL(href), APP)).toBe(false);
  });
});

describe('e2e specs', () => {
  it('never open an arbitrary workspace card', () => {
    const offenders = specFiles(E2E_DIR).filter((path) =>
      /a\[href\*="\/workspace\/"\]/.test(readFileSync(path, 'utf8')),
    );
    expect(offenders).toEqual([]);
  });
});
