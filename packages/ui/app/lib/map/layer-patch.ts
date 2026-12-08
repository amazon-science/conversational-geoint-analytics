/**
 * Translate an agent `set_layer_style` action into a map layer patch.
 *
 * Xylem has already validated the action (`fangorn.heartwood.mcp.map_layer_styles`)
 * and the sandbox SDK sends named colors as `#rrggbb`, so this only maps the
 * wire keys onto `MapLayerV1` fields. Anything that still is not a value the
 * map stores is dropped rather than persisted.
 *
 * - `style` (with `weight_field` / `color_field`) replaces the layer's style
 *   string; omitted, the current style stays.
 * - `color`, `opacity`, `width`, `label_field` patch only what is given;
 *   `""` for `color` or `label_field` resets that setting.
 */

import { formatLayerStyle } from "@/lib/map/layer-style";
import { isLayerColor, isLayerOpacity, isLayerWidth } from "@/lib/store/map-state";
import type { MapLayerPatch } from "@/lib/store/viewport-slice";

export function layerPatchFromAction(params: Record<string, unknown>): MapLayerPatch {
  const patch: MapLayerPatch = {};
  if (typeof params.style === "string" && params.style) {
    patch.style = formatLayerStyle({
      style: params.style,
      weightField: params.weight_field ? String(params.weight_field) : undefined,
      colorField: params.color_field ? String(params.color_field) : undefined,
    });
  }
  if (params.color === "") patch.color = null;
  else if (isLayerColor(params.color)) patch.color = params.color.toLowerCase();
  if (isLayerOpacity(params.opacity)) patch.opacity = params.opacity;
  if (isLayerWidth(params.width)) patch.width = params.width;
  if (params.label_field === "") patch.labelField = null;
  else if (typeof params.label_field === "string") patch.labelField = params.label_field;
  return patch;
}
