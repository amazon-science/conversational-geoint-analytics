/**
 * A map layer's style, as stored in the map's per-layer state.
 *
 * The stored value is one string so saved maps keep loading:
 *   "points" | "heatmap" | "boundaries"   — plain style
 *   "heatmap:<weightField>"                — heatmap weighted by a column
 *   "points:color=<colorField>"            — points/boundaries colored by a column
 *
 * The parameter rules (which style reads which field) live in
 * `fangorn.heartwood.mcp.map_layer_styles`, which Xylem and the sandbox SDK enforce;
 * `packages/tests/architecture/test_ui_map_styles.py` pins them to the viewport.
 */

const COLOR_PREFIX = "color=";

export interface LayerStyleSpec {
  style: string;
  /** Numeric column weighting a heatmap. */
  weightField?: string;
  /** Column whose value colors each feature. */
  colorField?: string;
}

export function parseLayerStyle(raw: string | undefined | null): LayerStyleSpec {
  const value = raw || "points";
  const sep = value.indexOf(":");
  if (sep < 0) return { style: value };
  const style = value.slice(0, sep) || "points";
  const rest = value.slice(sep + 1);
  if (!rest) return { style };
  if (rest.startsWith(COLOR_PREFIX)) {
    const colorField = rest.slice(COLOR_PREFIX.length);
    return colorField ? { style, colorField } : { style };
  }
  return { style, weightField: rest };
}

export function formatLayerStyle(spec: LayerStyleSpec): string {
  if (spec.colorField) return `${spec.style}:${COLOR_PREFIX}${spec.colorField}`;
  if (spec.weightField) return `${spec.style}:${spec.weightField}`;
  return spec.style;
}
