import { WebMercatorViewport } from "@deck.gl/core";
import { tableFromArrays, tableToIPC } from "apache-arrow";

test("core + arrow import", () => {
  const t = tableFromArrays({ __longitude: Float64Array.from([1, 2]), __latitude: Float64Array.from([3, 4]) });
  const buf = tableToIPC(t);
  expect(buf.length).toBeGreaterThan(0);
  const vp = new WebMercatorViewport({ longitude: 0, latitude: 0, zoom: 2, width: 800, height: 600 });
  const [x, y] = vp.project([0, 0]);
  expect(x).toBeCloseTo(400);
  expect(y).toBeCloseTo(300);
});