import { statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import {
  MAPLIBRE_WORKER_FILES,
  MAPLIBRE_WORKER_PUBLIC_DIR,
  MAPLIBRE_WORKER_URL,
} from '@/lib/maplibre-worker-config';

/**
 * scripts/copy-maplibre-worker.mjs stages MAPLIBRE_WORKER_FILES into
 * public/maplibre/ and map-viewport points setWorkerUrl at MAPLIBRE_WORKER_URL.
 * maplibre-gl v6 ships them as separate ES modules (worker + shared sibling); a
 * future major that renames or splits them would silently reproduce the blank
 * basemap in production — this fails unit CI instead of leaving the only guard
 * on the live-cluster E2E. See https://github.com/maplibre/maplibre-gl-js/issues/8018.
 */
describe('maplibre worker staging contract', () => {
  it('every staged worker file exists in the installed maplibre-gl dist', () => {
    const distDir = join(
      dirname(require.resolve('maplibre-gl/package.json')),
      'dist',
    );
    for (const file of MAPLIBRE_WORKER_FILES) {
      expect(() => statSync(join(distDir, file))).not.toThrow();
    }
  });

  it('the served worker url is derived from the staged dir and worker file', () => {
    expect(MAPLIBRE_WORKER_URL).toBe(
      `/${MAPLIBRE_WORKER_PUBLIC_DIR}/${MAPLIBRE_WORKER_FILES[0]}`,
    );
  });
});
