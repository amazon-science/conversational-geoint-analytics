/**
 * The chart→UI coupling for the derived basemap CSP origin.
 *
 * fangorn.basemapCspEnv emits BASEMAP_TILE_ORIGIN; proxy.ts reads that exact
 * name into img-src/font-src/connect-src. Pinning the string on the UI side
 * means a rename on either end fails a test instead of silently blocking every
 * tile — the server-side-invisible failure this MR exists to prevent. The Helm
 * side owns the env-var name in test_ui_basemap_config.py; this closes the
 * chain into the consumer.
 */

import {
  MAPLIBRE_WORKER_FILES,
  MAPLIBRE_WORKER_PUBLIC_DIR,
  MAPLIBRE_WORKER_URL,
} from "@/lib/maplibre-worker-config";

// Polyfill WHATWG primitives jsdom lacks — must run BEFORE require('next/server').
const webStreams = require("node:stream/web");
for (const name of [
  "ReadableStream",
  "WritableStream",
  "TransformStream",
  "TextEncoderStream",
  "TextDecoderStream",
]) {
  (global as any)[name] = (global as any)[name] ?? (webStreams as any)[name];
}
const primitives = require("next/dist/compiled/@edge-runtime/primitives");
(global as any).Request = (global as any).Request ?? primitives.Request;
(global as any).Response = (global as any).Response ?? primitives.Response;
(global as any).Headers = (global as any).Headers ?? primitives.Headers;

// The origin is only named on the production CSP branches.
jest.mock("@/lib/env", () => ({ env: { isProductionBuild: true } }));
jest.mock("@/lib/auth/better-auth-server", () => ({
  auth: { api: { getSession: jest.fn() } },
}));

const TILE_ORIGIN = "https://tiles.internal:8443";
const CARTO_DEFAULT = "basemaps.cartocdn.com";

async function cspDirectives(
  origin: string | undefined,
  { cloudFront = false }: { cloudFront?: boolean } = {},
): Promise<Record<string, string>> {
  let csp = "";
  await jest.isolateModulesAsync(async () => {
    // proxy.ts reads BASEMAP_TILE_ORIGIN at module load, so set it before require.
    if (origin === undefined) delete process.env.BASEMAP_TILE_ORIGIN;
    else process.env.BASEMAP_TILE_ORIGIN = origin;
    const { NextRequest } = require("next/server");
    const { proxy } = require("@/proxy");
    // /vendor is a public route, so proxy sets headers instead of redirecting.
    // x-amz-cf-id is what selects the strict nonce-based production branch.
    const res = await proxy(
      new NextRequest(new URL("http://localhost:3000/vendor"), {
        headers: cloudFront ? { "x-amz-cf-id": "test-cf-id" } : {},
      }),
    );
    csp = res.headers.get("Content-Security-Policy") ?? "";
  });
  return Object.fromEntries(
    csp
      .split(";")
      .map((directive) => directive.trim())
      .filter(Boolean)
      .map((directive) => {
        const [name, ...sources] = directive.split(/\s+/);
        return [name, sources.join(" ")];
      }),
  );
}

describe("proxy() basemap CSP origin", () => {
  const originalEnv = process.env;
  afterEach(() => {
    process.env = originalEnv;
  });

  it("names the derived tile origin in img-src, font-src and connect-src", async () => {
    const csp = await cspDirectives(TILE_ORIGIN);
    for (const directive of ["img-src", "font-src", "connect-src"]) {
      expect(csp[directive]).toContain(TILE_ORIGIN);
    }
  });

  it("falls back to the CARTO default when the origin is unset", async () => {
    const csp = await cspDirectives(undefined);
    for (const directive of ["img-src", "font-src", "connect-src"]) {
      expect(csp[directive]).toContain(CARTO_DEFAULT);
    }
  });
});

// The document viewer renders PNG/JPEG straight from a presigned S3 URL
// (<img src>), the first image in the app that loads from S3. Without the S3
// host in img-src every production branch blocks it and the viewer shows a
// blank box; PDFs are unaffected because they load through connect-src.
describe.each([
  ["non-CloudFront", false],
  ["CloudFront (nonce)", true],
])("proxy() production CSP, %s: presigned S3 images", (_name, cloudFront) => {
  const originalEnv = process.env;
  afterEach(() => {
    process.env = originalEnv;
  });

  it("allows S3 hosts in img-src, matching connect-src", async () => {
    const csp = await cspDirectives(undefined, { cloudFront });
    expect(csp["img-src"]).toContain("https://*.amazonaws.com");
    expect(csp["connect-src"]).toContain("https://*.amazonaws.com");
  });

  it("scopes img-src to the S3 host pattern, not any https origin", async () => {
    const csp = await cspDirectives(undefined, { cloudFront });
    const sources = csp["img-src"].split(" ");
    expect(sources).not.toContain("https:");
    expect(sources).not.toContain("*");
    expect(sources).toEqual(expect.arrayContaining(["'self'", "blob:", "data:"]));
  });

  it("still names the basemap tile origin in img-src", async () => {
    const csp = await cspDirectives(TILE_ORIGIN, { cloudFront });
    expect(csp["img-src"]).toContain(TILE_ORIGIN);
    expect(csp["img-src"]).toContain("https://*.amazonaws.com");
  });
});

describe("proxy() matcher — maplibre worker exclusion", () => {
  // Next applies the matcher anchored, so assert it anchored: an unanchored
  // test() re-tries at the inner "/" of /maplibre/… and gives a false pass.
  const { config } = require("@/proxy");
  const matcher = new RegExp(`^${config.matcher[0].source}$`);

  it("excludes the staged worker files so they never get the app CSP", () => {
    // Served without the app CSP so the module worker's ES-module import is not
    // refused on the 'strict-dynamic' branch — the silent blank-basemap path.
    for (const file of MAPLIBRE_WORKER_FILES) {
      expect(matcher.test(`/${MAPLIBRE_WORKER_PUBLIC_DIR}/${file}`)).toBe(false);
    }
    expect(matcher.test(MAPLIBRE_WORKER_URL)).toBe(false);
  });

  it("still runs on app routes so they keep their CSP", () => {
    expect(matcher.test("/")).toBe(true);
    expect(matcher.test("/workspace/abc")).toBe(true);
  });
});
