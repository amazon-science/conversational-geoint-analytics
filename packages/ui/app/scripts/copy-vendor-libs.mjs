#!/usr/bin/env node
/**
 * Stage the chart libraries artifact iframes load into public/vendor/.
 *
 * Artifact HTML references Plotly, D3 and Chart.js on public CDNs;
 * lib/utils/rewrite-cdn-urls.ts points those URLs at /vendor/ so artifacts
 * render without internet access. The files come from the installed npm
 * packages, so they arrive through the same registry and lockfile hashes as
 * every other dependency, and the served version always matches the pin
 * (lib/vendor-libs-config.js lists them).
 * Run before `next build` (prebuild) and before `next dev` (dev start command).
 */
import { createRequire } from "node:module";
import { copyFile, mkdir, readFile } from "node:fs/promises";
import { dirname, join } from "node:path";

import { VENDOR_LIBS, VENDOR_PUBLIC_DIR } from "../lib/vendor-libs-config.js";

const require = createRequire(import.meta.url);

// d3 and chart.js export neither ./package.json nor their dist files, so walk
// up from the main entry to the package root.
async function packageRoot(name) {
  let dir = dirname(require.resolve(name));
  for (;;) {
    try {
      const manifest = JSON.parse(await readFile(join(dir, "package.json"), "utf8"));
      if (manifest.name === name) return dir;
    } catch {
      // no package.json at this level
    }
    const parent = dirname(dir);
    if (parent === dir) throw new Error(`cannot locate the ${name} package root`);
    dir = parent;
  }
}

async function main() {
  const outDir = join(process.cwd(), "public", VENDOR_PUBLIC_DIR);
  await mkdir(outDir, { recursive: true });
  for (const { pkg, file, served } of VENDOR_LIBS) {
    await copyFile(join(await packageRoot(pkg), file), join(outDir, served));
  }
  console.log(`[copy-vendor-libs] staged ${VENDOR_LIBS.length} files -> public/${VENDOR_PUBLIC_DIR}/`);
}

main().catch((error) => {
  console.error("[copy-vendor-libs] failed:", error.message);
  process.exit(1);
});
