/**
 * CONTRACT under test (hooks/auth/utils.ts):
 *
 * isServerSide(): boolean
 *   - Returns true when `window` is undefined (SSR), false in a browser/jsdom.
 *
 * That is the whole module. The group-extraction and admin-detection helpers
 * this file used to cover are gone: nothing imported them, and their notion of
 * "admin" (any group *containing* "admin", or any address starting "admin@")
 * was far wider than the check that actually gates anything. Claims-to-role
 * resolution lives in Warden (src/warden/fangorn/warden/auth/role_mapper.py) and is
 * covered by src/warden/tests/auth/test_role_mapper.py; the UI reads the
 * resolved role back through useUserProfile().isAdmin.
 */

import { isServerSide } from '@/hooks/auth/utils';

describe('isServerSide', () => {
  it('returns false in a jsdom (browser-like) environment', () => {
    expect(isServerSide()).toBe(false);
  });
});
