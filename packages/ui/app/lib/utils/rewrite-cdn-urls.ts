/**
 * Rewrite known chart-library CDN URLs in artifact HTML to local /vendor/ paths.
 *
 * Artifacts render in a sandboxed iframe under a strict CSP (no network), so an
 * external CDN <script> can't load. The vendored libraries are served from
 * /vendor/ (staged by scripts/copy-vendor-libs.mjs) and then inlined into
 * the document by useInlinedVendorHtml — so a rewritten URL actually runs.
 *
 * Each pattern must consume the WHOLE CDN URL (including any @version/dist/…
 * suffix); matching only a prefix leaves the suffix behind and yields a 404
 * path like "/vendor/chart.min.js@4.4.0/dist/chart.umd.min.js", so the vendored
 * copy never loads and the chart renders blank.
 */
const CDN_REWRITES: [RegExp, string][] = [
  [/https?:\/\/cdn\.plot\.ly\/plotly-[^"'\s]+/g, "/vendor/plotly.min.js"],
  [/https?:\/\/cdn\.jsdelivr\.net\/npm\/d3@[^"'\s]+/g, "/vendor/d3.min.js"],
  [/https?:\/\/cdn\.jsdelivr\.net\/npm\/chart\.js[^"'\s]*/g, "/vendor/chart.min.js"],
];

export function rewriteCdnUrls(html: string): string {
  let result = html;
  for (const [pattern, replacement] of CDN_REWRITES) {
    result = result.replace(pattern, replacement);
  }
  return result;
}
