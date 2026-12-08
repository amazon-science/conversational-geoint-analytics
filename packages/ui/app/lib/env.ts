export const env = {
  /** Next.js standalone build (always true in containers) */
  isProductionBuild: process.env.NODE_ENV === 'production',
  /** Real deployment requiring HTTPS, secure cookies, strict CSP */
  requireSecureTransport:
    process.env.NODE_ENV === 'production' && !process.env.FANGORN_LOCAL_DEV,
  /** Local dev or review cluster running over HTTP */
  allowInsecureTransport:
    !!process.env.FANGORN_LOCAL_DEV || process.env.NODE_ENV !== 'production',
  /** Test seed endpoint and dev tools should be available */
  enableTestHelpers:
    process.env.FANGORN_LOCAL_DEV === 'true' ||
    process.env.ENABLE_TEST_SEED === 'true',
  /**
   * Server-only shared secret gating the test-seed endpoint. The endpoint
   * mints real ADMIN sessions, so being enabled is not enough — callers must
   * present this value in the x-test-seed-secret header. Unset while the
   * endpoint is enabled is a deployment misconfig (the route fails closed).
   */
  testSeedSecret: process.env.TEST_SEED_SECRET,
} as const;
