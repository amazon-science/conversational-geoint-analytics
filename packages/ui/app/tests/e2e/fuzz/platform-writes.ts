import type { Page } from '@playwright/test';

/**
 * Keep the fuzzer from changing platform state.
 *
 * The fuzz specs click at random as the seeded admin, against the real
 * services of a shared cluster. The admin pane can write state that is
 * platform-wide and outlives the run: MCP server registrations and tool
 * curation in Xylem's gateway, and Entmoot's skills, system prompt, context
 * blocks and LLM settings. A random click there persists for every later MR on
 * the cluster — on 2026-11-05 a fuzz run on review10 hid
 * roots-mlops-training/DeployRegisteredModel and every later capabilities run there
 * failed with "Unknown tool".
 *
 * Reads still go through, so the fuzzer exercises the admin UI as before; a
 * blocked write fails like a network error, which the UI must handle anyway.
 * Workspace data is not covered: the fuzzer owns what it creates there.
 */

const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

/** Paths whose writes change platform-wide state, by service. */
const PLATFORM_WRITE_PATHS = [
  /\/entmoot\/api\/v\d+\/admin(?:[/?]|$)/,
  /\/xylem\/api\/v\d+\/gateway\/servers(?:[/?]|$)/,
];

/** Whether a request would change platform-wide state. */
export function isPlatformWrite(method: string, url: string): boolean {
  if (READ_METHODS.has(method.toUpperCase())) return false;
  const { pathname } = new URL(url);
  return PLATFORM_WRITE_PATHS.some((pattern) => pattern.test(pathname));
}

/** Abort every platform-state write the page makes; let all else through. */
export async function blockPlatformWrites(page: Page): Promise<void> {
  await page.route(
    (url) => PLATFORM_WRITE_PATHS.some((pattern) => pattern.test(url.pathname)),
    (route) => {
      const request = route.request();
      if (isPlatformWrite(request.method(), request.url())) {
        return route.abort('blockedbyclient');
      }
      return route.fallback();
    },
  );
}
