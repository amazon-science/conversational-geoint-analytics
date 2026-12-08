/**
 * This file contains non-React utility functions
 *
 * Note on admin checks: there are none here. Claims-to-role resolution belongs
 * to Warden (src/warden/fangorn/warden/auth/role_mapper.py), which writes users.role
 * during the OAuth callback; the UI reads it back via useUserProfile().isAdmin.
 * This module used to carry its own group-sniffing implementation, which was
 * unreachable and — matching any group merely *containing* "admin", plus any
 * address beginning "admin@" — far looser than the check that counts.
 */

/**
 * Check if the code is running on the server (during SSR)
 * This is used to safely handle components that should only run on the client
 */
export function isServerSide(): boolean {
  return typeof window === 'undefined';
}
