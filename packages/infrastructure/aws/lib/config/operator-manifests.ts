/**
 * Loader for the shared operator image/chart manifests.
 *
 * `packages/infrastructure/operator-images.manifest` and
 * `operator-charts.manifest` are the single source of truth for the upstream
 * artifacts mirrored into per-env ECR. The shell side (mirror-base-images.sh,
 * mirror-charts.sh, bundle.sh) loops over the same files via _manifest-lib.sh;
 * CDK reads them here so the ECR repos it creates can never drift from what
 * the scripts push.
 *
 * Only the fields CDK needs are extracted (repo/chart names) — version
 * variables like ${DBMATE_VERSION} are left unresolved since repo creation
 * is tag-agnostic.
 */

import * as fs from "fs";
import * as path from "path";

/**
 * Locate packages/infrastructure/<name> by walking up from cwd.
 *
 * Runs under tsx (ESM — no __dirname) and ts-jest (CJS — no import.meta),
 * so filesystem discovery from process.cwd() is the only portable anchor.
 * Both `cdk synth` and jest run with cwd = packages/infrastructure/aws;
 * the walk also covers invocation from the repo root or packages/.
 */
function findManifest(name: string): string {
  let dir = process.cwd();
  for (;;) {
    for (const candidate of [
      // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
      path.join(dir, name), // cwd inside packages/infrastructure
      // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
      path.join(dir, "..", name), // cwd = packages/infrastructure/aws
      // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
      path.join(dir, "packages", "infrastructure", name), // cwd = repo root
    ]) {
      if (fs.existsSync(candidate)) {
        return candidate;
      }
    }
    const parent = path.dirname(dir);
    if (parent === dir) {
      throw new Error(
        `Could not locate ${name} walking up from ${process.cwd()}`
      );
    }
    dir = parent;
  }
}

/** Parse a pipe-delimited manifest, returning the requested field per line. */
function manifestField(name: string, fieldIdx: number): string[] {
  const file = findManifest(name);
  return fs
    .readFileSync(file, "utf-8")
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith("#"))
    .map((line, i) => {
      const fields = line.split("|");
      if (fields.length <= fieldIdx || !fields[fieldIdx]) {
        throw new Error(`Malformed line ${i + 1} in ${file}: ${line}`);
      }
      return fields[fieldIdx];
    });
}

/**
 * ECR repo paths (field 4: `ecr_repo`) for all mirrored operator images.
 * Each becomes an ECR repo `fangorn-<env>/<path>`.
 */
export function operatorImageRepos(): string[] {
  return manifestField("operator-images.manifest", 3);
}

/**
 * Chart names (field 1: `name`) for all mirrored operator charts.
 * Each becomes an ECR repo `fangorn-<env>-helm/<chart>`.
 */
export function operatorChartRepos(): string[] {
  return manifestField("operator-charts.manifest", 0);
}
