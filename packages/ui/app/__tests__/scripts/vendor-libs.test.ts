import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { VENDOR_LIBS, VENDOR_PUBLIC_DIR } from '@/lib/vendor-libs-config';
import { rewriteCdnUrls } from '@/lib/utils/rewrite-cdn-urls';

/**
 * scripts/copy-vendor-libs.mjs stages each VENDOR_LIBS file out of node_modules
 * into public/vendor/, and rewrite-cdn-urls points artifact CDN URLs there. A
 * package that moves its dist file, or a rewrite target nothing stages, breaks
 * artifact charts with no error — this fails unit CI instead.
 */
describe('vendored chart library staging', () => {
  let cwd: string;

  beforeAll(() => {
    cwd = mkdtempSync(join(tmpdir(), 'vendor-libs-'));
    execFileSync('node', [join(__dirname, '../../scripts/copy-vendor-libs.mjs')], { cwd });
  });

  afterAll(() => rmSync(cwd, { recursive: true, force: true }));

  it.each(VENDOR_LIBS.map((lib) => [lib.served]))('stages %s into public/vendor/', (served) => {
    expect(statSync(join(cwd, 'public', VENDOR_PUBLIC_DIR, served)).size).toBeGreaterThan(50_000);
  });

  it.each([
    'https://cdn.plot.ly/plotly-2.35.2.min.js',
    'https://cdn.jsdelivr.net/npm/d3@7/dist/d3.min.js',
    'https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js',
  ])('rewrites %s to a staged file', (url) => {
    const src = rewriteCdnUrls(`<script src="${url}"></script>`).match(/src="([^"]+)"/)?.[1];
    expect(VENDOR_LIBS.map((lib) => `/${VENDOR_PUBLIC_DIR}/${lib.served}`)).toContain(src);
  });
});
