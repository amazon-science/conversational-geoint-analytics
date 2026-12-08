/**
 * Service Worker for basemap tile caching.
 *
 * Intercepts requests to tile servers and serves from cache when available
 * (cache-first strategy). Tiles are immutable vector/raster data that rarely
 * change, so aggressive caching is safe.
 *
 * Cached: vector tiles (.pbf), sprites (.png, .json), glyphs, tilejson
 * Not cached: anything else (API calls, app assets — handled by browser/Next.js)
 */

const CACHE_NAME = 'fangorn-basemap-v1';

// Max cache size in entries — prevents unbounded growth.
// ~50MB at ~20KB avg per tile = ~2500 tiles = good coverage of a city-scale area.
const MAX_CACHE_ENTRIES = 2500;

// Patterns that identify basemap tile/asset requests
const TILE_PATTERNS = [
  /tiles\.basemaps\.cartocdn\.com/,
  /basemaps\.cartocdn\.com.*\/(sprite|fonts|vector)\//,
];

function isTileRequest(url) {
  return TILE_PATTERNS.some((pattern) => pattern.test(url));
}

// Install — pre-cache nothing, populate on first use
self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  // Clean up old cache versions
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((key) => key.startsWith('fangorn-basemap-') && key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      )
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = event.request.url;

  // Only intercept tile/basemap requests
  if (!isTileRequest(url)) return;

  event.respondWith(
    caches.open(CACHE_NAME).then(async (cache) => {
      // Cache-first: try cache, fall back to network
      const cached = await cache.match(event.request);
      if (cached) return cached;

      try {
        const response = await fetch(event.request);
        if (response.ok) {
          // Clone before caching (response body can only be consumed once)
          cache.put(event.request, response.clone());
          // Evict oldest entries if cache is too large
          trimCache(cache);
        }
        return response;
      } catch (err) {
        // Network failure — return a minimal error response rather than crashing
        return new Response('', { status: 503, statusText: 'Tile unavailable' });
      }
    })
  );
});

async function trimCache(cache) {
  const keys = await cache.keys();
  if (keys.length > MAX_CACHE_ENTRIES) {
    // Delete oldest entries (first in = first out)
    const toDelete = keys.slice(0, keys.length - MAX_CACHE_ENTRIES);
    await Promise.all(toDelete.map((key) => cache.delete(key)));
  }
}
