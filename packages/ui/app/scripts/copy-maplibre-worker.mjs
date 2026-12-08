#!/usr/bin/env node
/**
 * Stage maplibre-gl's web worker into public/ so the basemap can render.
 *
 * maplibre-gl v6 no longer inlines its worker; it ships `maplibre-gl-worker.mjs`
 * as a separate ES module that imports `maplibre-gl-shared.mjs` by a relative
 * specifier. A bundler `new URL(..., import.meta.url)` reference emits only the
 * worker file, not that sibling, so the worker aborts loading and the map draws
 * a blank basemap with no error. Serving both files co-located as static assets
 * lets the module worker resolve its own relative import.
 *
 * map-viewport.tsx points MapLibre at `/maplibre/maplibre-gl-worker.mjs`
 * (setWorkerUrl); this copies both files there from the installed package, so
 * the served version always matches the resolved maplibre-gl — no vendored copy
 * to drift on a version bump. Run before `next build` (prebuild) and before
 * `next dev` (dev start command).
 *
 * This is MapLibre's documented Next.js/Turbopack setup, not a local workaround:
 * https://github.com/maplibre/maplibre-gl-js/pull/8128 (the silent blank-map
 * failure it fixes is https://github.com/maplibre/maplibre-gl-js/issues/8018).
 */
import { createRequire } from "node:module";
import { mkdir, copyFile } from "node:fs/promises";
import { dirname, join } from "node:path";

import {
  MAPLIBRE_WORKER_FILES,
  MAPLIBRE_WORKER_PUBLIC_DIR,
} from "../lib/maplibre-worker-config.js";

const require = createRequire(import.meta.url);

async function main() {
  const distDir = join(dirname(require.resolve("maplibre-gl/package.json")), "dist");
  const outDir = join(process.cwd(), "public", MAPLIBRE_WORKER_PUBLIC_DIR);
  await mkdir(outDir, { recursive: true });
  for (const file of MAPLIBRE_WORKER_FILES) {
    await copyFile(join(distDir, file), join(outDir, file));
  }
  console.log(
    `[copy-maplibre-worker] staged ${MAPLIBRE_WORKER_FILES.length} files -> public/${MAPLIBRE_WORKER_PUBLIC_DIR}/`,
  );
}

main().catch((error) => {
  console.error("[copy-maplibre-worker] failed:", error.message);
  process.exit(1);
});
