// Single source of truth for maplibre-gl's worker staging. map-viewport points
// setWorkerUrl at MAPLIBRE_WORKER_URL; scripts/copy-maplibre-worker.mjs stages
// MAPLIBRE_WORKER_FILES into public/<MAPLIBRE_WORKER_PUBLIC_DIR>/. Deriving both
// from here keeps the served path and the copy destination from drifting apart
// (the failure mode is a silent blank basemap). Plain ESM with no import.meta so
// the .mjs node script, the .tsx component, and jest can all import it.

/** public/<dir>/ the worker files are staged into and served from. */
export const MAPLIBRE_WORKER_PUBLIC_DIR = "maplibre";

/**
 * maplibre-gl v6 ships the worker and its shared sibling as separate ES modules;
 * both must be served co-located (the module worker resolves
 * `./maplibre-gl-shared.mjs` relative to its own URL). The worker entry is first.
 */
export const MAPLIBRE_WORKER_FILES = [
  "maplibre-gl-worker.mjs",
  "maplibre-gl-shared.mjs",
];

/** URL handed to maplibregl.setWorkerUrl. */
export const MAPLIBRE_WORKER_URL = `/${MAPLIBRE_WORKER_PUBLIC_DIR}/${MAPLIBRE_WORKER_FILES[0]}`;
