/**
 * Kept separate from values-generator.ts so tests can import it without
 * executing that module's top-level main(), which parses argv and can exit.
 *
 * Format a rendered CDK context object into the `-c 'key=value'` argument string
 * the deploy scripts feed to `cdk deploy` (via `CDK_EXTRA_ARGS`).
 */

/**
 * Context keys the deploy scripts pass to `cdk deploy` explicitly (so an
 * operator's `-c environment=…` override is honored), therefore omitted from
 * the generated `CDK_EXTRA_ARGS` — a duplicate `-c` for the same key is
 * ambiguous.
 */
export const CDK_CONTEXT_KEYS_PASSED_SEPARATELY = new Set([
  "environment",
  "account",
  "region",
]);

/**
 * Turn a rendered CDK context object into the exact `-c 'key=value'` argument
 * string for `cdk deploy`. Each of the three steps would break a deploy
 * silently if it regressed:
 *   - drop `environment`/`account`/`region` (passed separately; a duplicate
 *     `-c` would be ambiguous);
 *   - drop empty-valued keys (an inherited/unset value must fall back to CDK's
 *     own derivation, not arrive as `-c key=`);
 *   - single-quote-escape each value so a value containing a quote can't break
 *     out of the shell argument.
 */
export function formatCdkContextArgs(context: Record<string, string>): string {
  return Object.entries(context)
    .filter(
      ([key, value]) =>
        value !== "" && !CDK_CONTEXT_KEYS_PASSED_SEPARATELY.has(key)
    )
    .map(([key, value]) => `-c '${key}=${value.replace(/'/g, "'\\''")}'`)
    .join(" ");
}
