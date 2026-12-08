/**
 * Contract under test — lib/map/category-colors.ts
 *
 * buildCategoryColorScale(field, values, maxColors?) assigns palette colors to
 * the most common values (ties broken by value), folds the rest into "Other",
 * and gives null/undefined/NaN/blank values a separate "missing" swatch.
 */
import {
  CATEGORY_PALETTE,
  MISSING_COLOR,
  OTHER_COLOR,
  buildCategoryColorScale,
  categoryKey,
} from "@/lib/map/category-colors";

describe("categoryKey", () => {
  it.each([null, undefined, Number.NaN, "", "  "])("treats %p as missing", (v) => {
    expect(categoryKey(v)).toBeNull();
  });

  it("stringifies numbers, bigints and booleans so ids group together", () => {
    expect(categoryKey(3)).toBe("3");
    expect(categoryKey(BigInt(3))).toBe("3");
    expect(categoryKey(true)).toBe("true");
  });
});

describe("buildCategoryColorScale", () => {
  it("ranks values by count, then by value, and colors them in palette order", () => {
    const scale = buildCategoryColorScale("kind", ["b", "a", "c", "a", "b", "a"]);

    expect(scale.legend.map((e) => [e.kind, e.label, e.count])).toEqual([
      ["value", "a", 3],
      ["value", "b", 2],
      ["value", "c", 1],
    ]);
    expect(scale.colorOf("a")).toEqual(CATEGORY_PALETTE[0]);
    expect(scale.colorOf("b")).toEqual(CATEGORY_PALETTE[1]);
    expect(scale.colorOf("c")).toEqual(CATEGORY_PALETTE[2]);
  });

  it("is deterministic regardless of input order", () => {
    const one = buildCategoryColorScale("k", ["x", "y", "z"]);
    const two = buildCategoryColorScale("k", ["z", "y", "x"]);

    expect(two.legend).toEqual(one.legend);
  });

  it("folds values past the palette into Other", () => {
    const values = Array.from({ length: 12 }, (_, i) => `v${String(i).padStart(2, "0")}`);
    const scale = buildCategoryColorScale("id", values);

    const other = scale.legend.at(-1)!;
    expect(scale.legend).toHaveLength(CATEGORY_PALETTE.length + 1);
    expect(other).toEqual({ kind: "other", label: "Other (3 values)", color: OTHER_COLOR, count: 3 });
    expect(scale.otherValueCount).toBe(3);
    expect(scale.colorOf("v11")).toEqual(OTHER_COLOR);
    expect(scale.colorOf("never-seen")).toEqual(OTHER_COLOR);
  });

  it("gives missing values their own swatch, listed last", () => {
    const scale = buildCategoryColorScale("k", ["a", null, undefined, ""]);

    expect(scale.legend.at(-1)).toEqual({
      kind: "missing",
      label: "(missing)",
      color: MISSING_COLOR,
      count: 3,
    });
    expect(scale.colorOf(null)).toEqual(MISSING_COLOR);
  });

  it("respects a smaller maxColors", () => {
    const scale = buildCategoryColorScale("k", ["a", "b", "c"], 1);

    expect(scale.legend.map((e) => e.label)).toEqual(["a", "Other (2 values)"]);
  });

  it("uses distinct colors for every palette slot", () => {
    const keys = new Set(CATEGORY_PALETTE.map((c) => c.join(",")));
    expect(keys.size).toBe(CATEGORY_PALETTE.length);
    expect(keys.has(OTHER_COLOR.join(","))).toBe(false);
  });
});
