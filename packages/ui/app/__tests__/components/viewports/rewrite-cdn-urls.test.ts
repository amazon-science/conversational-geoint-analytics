/**
 * rewriteCdnUrls maps known chart-library CDN URLs to local /vendor/ paths so
 * useInlinedVendorHtml can inline them (the artifact iframe CSP blocks network).
 *
 * Regression: the chart.js pattern used to match only the ".../npm/chart.js"
 * prefix, leaving the "@version/dist/…" suffix behind — producing the 404 path
 * "/vendor/chart.min.js@4.4.0/dist/chart.umd.min.js", so the vendored Chart.js
 * never loaded and the chart rendered blank.
 */
import { rewriteCdnUrls } from "@/lib/utils/rewrite-cdn-urls";

describe("rewriteCdnUrls", () => {
  it("rewrites a versioned chart.js CDN URL to the vendored path (no leftover suffix)", () => {
    const html =
      '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>';
    const out = rewriteCdnUrls(html);
    expect(out).toBe('<script src="/vendor/chart.min.js"></script>');
    expect(out).not.toContain("cdn.jsdelivr.net");
    expect(out).not.toContain("@4.4.0");
  });

  it("rewrites bare chart.js (no version) too", () => {
    const html = '<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>';
    expect(rewriteCdnUrls(html)).toBe('<script src="/vendor/chart.min.js"></script>');
  });

  it("rewrites a versioned d3 CDN URL to the vendored path", () => {
    const html =
      '<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>';
    expect(rewriteCdnUrls(html)).toBe('<script src="/vendor/d3.min.js"></script>');
  });

  it.each(["2.35.2", "3.0.1", "latest"])(
    "rewrites a plotly %s CDN URL to the one vendored copy",
    (version) => {
      const html = `<script src="https://cdn.plot.ly/plotly-${version}.min.js"></script>`;
      expect(rewriteCdnUrls(html)).toBe('<script src="/vendor/plotly.min.js"></script>');
    },
  );

  it("leaves unrelated URLs and inline content untouched", () => {
    const html =
      '<img src="data:image/png;base64,AAAA"><a href="https://example.com">x</a>';
    expect(rewriteCdnUrls(html)).toBe(html);
  });
});
