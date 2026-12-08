// Single source of truth for the chart libraries staged into public/vendor/.
// scripts/copy-vendor-libs.mjs copies each `file` out of its npm `pkg` to
// `served`; lib/utils/rewrite-cdn-urls.ts points artifact CDN URLs at those
// names. Plain ESM with no import.meta so the .mjs node script and jest can both
// import it.

/** public/<dir>/ the libraries are staged into and served from. */
export const VENDOR_PUBLIC_DIR = "vendor";

export const VENDOR_LIBS = [
  { pkg: "plotly.js-dist-min", file: "plotly.min.js", served: "plotly.min.js" },
  { pkg: "d3", file: "dist/d3.min.js", served: "d3.min.js" },
  { pkg: "chart.js", file: "dist/chart.umd.js", served: "chart.min.js" },
];
