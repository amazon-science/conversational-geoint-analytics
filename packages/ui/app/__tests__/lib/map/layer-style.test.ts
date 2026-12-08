/**
 * Contract under test — lib/map/layer-style.ts
 *
 * A map layer's style is stored as one string so saved maps keep loading:
 * "points", "heatmap:<weightField>", "points:color=<colorField>".
 */
import { formatLayerStyle, parseLayerStyle } from "@/lib/map/layer-style";

describe("parseLayerStyle", () => {
  it.each([
    ["points", { style: "points" }],
    ["heatmap", { style: "heatmap" }],
    ["heatmap:tonnage", { style: "heatmap", weightField: "tonnage" }],
    ["points:color=cluster_id", { style: "points", colorField: "cluster_id" }],
    ["boundaries:color=region", { style: "boundaries", colorField: "region" }],
    ["points:color=", { style: "points" }],
    ["points:", { style: "points" }],
    ["", { style: "points" }],
  ])("reads %p", (raw, expected) => {
    expect(parseLayerStyle(raw)).toEqual(expected);
  });

  it("treats a missing style as points", () => {
    expect(parseLayerStyle(undefined)).toEqual({ style: "points" });
    expect(parseLayerStyle(null)).toEqual({ style: "points" });
  });

  it("keeps a field name that itself contains a colon", () => {
    expect(parseLayerStyle("points:color=a:b")).toEqual({ style: "points", colorField: "a:b" });
  });
});

describe("formatLayerStyle", () => {
  it.each([
    [{ style: "points" }, "points"],
    [{ style: "heatmap", weightField: "tonnage" }, "heatmap:tonnage"],
    [{ style: "points", colorField: "cluster_id" }, "points:color=cluster_id"],
  ])("writes %p", (spec, expected) => {
    expect(formatLayerStyle(spec)).toBe(expected);
  });

  it("round-trips through parseLayerStyle", () => {
    for (const raw of ["points", "heatmap:w", "boundaries:color=c"]) {
      expect(formatLayerStyle(parseLayerStyle(raw))).toBe(raw);
    }
  });
});
