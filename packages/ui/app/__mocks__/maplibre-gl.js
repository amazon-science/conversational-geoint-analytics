// maplibre-gl v6 is ESM-only and GPU-bound: jest's resolver can't load it and
// jsdom can't run it. map-viewport imports the namespace directly to call
// setWorkerUrl at module load and to pass `mapLib` to react-map-gl (itself
// stubbed in the map tests). This inert stand-in lets those modules import
// without touching WebGL; setWorkerUrl is a jest.fn so the wiring can be
// asserted (map-viewport-worker.test.tsx), and the real worker is covered by
// the basemap E2E.
module.exports = {
  setWorkerUrl: jest.fn(),
  Map: class {},
  NavigationControl: class {},
  Marker: class {},
  Popup: class {},
};
