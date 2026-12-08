/**
 * Coercions for CDK context values.
 *
 * `cdk deploy -c key=value` delivers every context value as a string; the same
 * key set in `cdk.json` may be a real number, boolean, or array. These helpers
 * normalize both origins into the shapes the config layer expects, and — the
 * important part — turn "unset" and "blank" into `undefined` so a tier-derived
 * default still applies rather than being overwritten with a junk value.
 *
 * The tri-state on/off coercion, `parseBooleanContext`, lives in `environments`
 * instead — the `dbIamAuth` kill-switch delegates to it.
 */

/**
 * Parse a context value that should be an integer.
 *
 * @returns the number, or `undefined` when unset, blank, or non-numeric — so
 *   the caller falls back to its default instead of consuming `NaN`.
 */
export function parseIntOrUndefined(raw: unknown): number | undefined {
  if (raw === undefined || raw === null || raw === "") return undefined;
  const value = Number(raw);
  return Number.isFinite(value) ? value : undefined;
}

/**
 * Parse a context value that should be a list of ids (e.g. subnet ids).
 *
 * Accepts a comma-separated string (`-c privateSubnetIds=a,b,c`) or an array
 * (a `cdk.json` list), trimming blanks. Returns `undefined` when unset/blank so
 * the caller keeps its default rather than an empty list — which for an
 * imported VPC would be a silently subnet-less deploy.
 */
export function parseIdList(raw: unknown): string[] | undefined {
  if (Array.isArray(raw)) {
    const items = raw.map((v) => String(v).trim()).filter(Boolean);
    return items.length > 0 ? items : undefined;
  }
  if (typeof raw === "string" && raw.trim() !== "") {
    const items = raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    return items.length > 0 ? items : undefined;
  }
  return undefined;
}
