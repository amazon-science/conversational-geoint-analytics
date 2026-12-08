/**
 * Categorical coloring for a map layer: each feature colored by its value of
 * one column (a category, cluster or entity id), with a legend.
 *
 * The most common values get distinct palette colors; the rest share "Other",
 * and features with no value get a separate "missing" swatch. Ranking by count
 * (ties by value) makes the assignment deterministic for the same data, so a
 * re-render never reshuffles colors.
 */

export type Rgba = [number, number, number, number];

/** `[r, g, b, a]` → `#rrggbb` (alpha dropped). */
export function rgbaToHex(rgba: readonly number[]): string {
  return (
    "#" +
    rgba
      .slice(0, 3)
      .map((c) => Math.max(0, Math.min(255, Math.round(c))).toString(16).padStart(2, "0"))
      .join("")
  );
}

const ALPHA = 210;

/**
 * Paul Tol's "muted" scheme: nine hues distinguishable under the common forms
 * of color-vision deficiency, legible on both the light and dark basemaps.
 */
export const CATEGORY_PALETTE: readonly Rgba[] = [
  [204, 102, 119, ALPHA], // rose
  [51, 34, 136, ALPHA], // indigo
  [221, 204, 119, ALPHA], // sand
  [17, 119, 51, ALPHA], // green
  [136, 204, 238, ALPHA], // cyan
  [136, 34, 85, ALPHA], // wine
  [68, 170, 153, ALPHA], // teal
  [153, 153, 51, ALPHA], // olive
  [170, 68, 153, ALPHA], // purple
];

export const OTHER_COLOR: Rgba = [140, 140, 140, ALPHA];
export const MISSING_COLOR: Rgba = [200, 200, 200, 90];

export type LegendEntryKind = "value" | "other" | "missing";

export interface LegendEntry {
  kind: LegendEntryKind;
  label: string;
  color: Rgba;
  /** Features drawn with this entry's color. */
  count: number;
}

export interface CategoryColorScale {
  field: string;
  /** Entries in legend order: values by count, then Other, then missing. */
  legend: LegendEntry[];
  /** Distinct values folded into "Other". */
  otherValueCount: number;
  colorOf(value: unknown): Rgba;
}

/** The value's category key, or null when the feature has no value. */
export function categoryKey(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "number" && Number.isNaN(value)) return null;
  const key = typeof value === "bigint" ? value.toString() : String(value);
  return key.trim() === "" ? null : key;
}

export function buildCategoryColorScale(
  field: string,
  values: Iterable<unknown>,
  maxColors: number = CATEGORY_PALETTE.length,
): CategoryColorScale {
  const counts = new Map<string, number>();
  let missing = 0;
  for (const v of values) {
    const key = categoryKey(v);
    if (key === null) missing++;
    else counts.set(key, (counts.get(key) ?? 0) + 1);
  }

  const ranked = [...counts.entries()].sort(
    (a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0),
  );
  const limit = Math.max(0, Math.min(maxColors, CATEGORY_PALETTE.length));
  const colored = ranked.slice(0, limit);
  const rest = ranked.slice(limit);

  const assigned = new Map<string, Rgba>();
  const legend: LegendEntry[] = colored.map(([key, count], i) => {
    assigned.set(key, CATEGORY_PALETTE[i]);
    return { kind: "value", label: key, color: CATEGORY_PALETTE[i], count };
  });
  if (rest.length > 0) {
    legend.push({
      kind: "other",
      label: `Other (${rest.length} value${rest.length === 1 ? "" : "s"})`,
      color: OTHER_COLOR,
      count: rest.reduce((sum, [, c]) => sum + c, 0),
    });
  }
  if (missing > 0) {
    legend.push({ kind: "missing", label: "(missing)", color: MISSING_COLOR, count: missing });
  }

  return {
    field,
    legend,
    otherValueCount: rest.length,
    colorOf(value: unknown): Rgba {
      const key = categoryKey(value);
      if (key === null) return MISSING_COLOR;
      return assigned.get(key) ?? OTHER_COLOR;
    },
  };
}
