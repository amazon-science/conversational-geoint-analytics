"use client";

/**
 * The map's "Layers" panel: every layer on THIS map, with controls to
 * hide/show, recolor, fade, resize, restyle, color by a column, label by a
 * column, reorder, remove, "only this", "show all" and "remove all".
 *
 * Map-local: it writes this viewport's own `MapViewportStateV1` through the
 * store by viewport ID, never through the target-map facade. The style menu's
 * options are pinned to what Xylem accepts by
 * `packages/tests/architecture/test_ui_map_styles.py`.
 */

import { useMemo, useState } from "react";
import type { GeoJSONFeatureCollection } from "@fangorn/core";
import { useObjectData } from "@/hooks/use-workspace-objects";
import { formatLayerStyle, parseLayerStyle } from "@/lib/map/layer-style";
import { MAP_LAYER_WIDTH_RANGE, isLayerVisible } from "@/lib/store/map-state";
import { useViewportStore } from "@/lib/store/viewport-slice";
import type { MapLayerV1 } from "@/lib/types/viewport-types";

/** Width the panel shows for a layer with no width of its own. */
const DEFAULT_WIDTH = 3;

/** Columns the panel never offers for color-by or labels. */
const HIDDEN_COLUMNS = new Set(["geometry", "geom", "wkb_geometry", "_feature_id"]);

function rgbToHex([r, g, b]: readonly number[]): string {
  return `#${[r, g, b].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

interface MapLayersPanelProps {
  viewportId: string;
  layers: MapLayerV1[];
  /** The automatic color for the layer at this position (RGBA). */
  autoColorOf: (index: number) => readonly number[];
}

export function MapLayersPanel({ viewportId, layers, autoColorOf }: MapLayersPanelProps) {
  const setMapLayers = useViewportStore((s) => s.setMapLayers);
  const clearMapLayers = useViewportStore((s) => s.clearMapLayers);
  const hiddenCount = layers.filter((l) => !isLayerVisible(l)).length;

  return (
    <div
      className="absolute top-0 left-0 z-30 h-full w-[260px] bg-card/95 backdrop-blur-sm border-r border-subtle overflow-y-auto"
      data-map-layers-panel
    >
      <div className="flex items-center gap-2 h-[30px] px-2 border-b border-subtle shrink-0">
        <span className="text-[10px] font-medium text-content-secondary">Layers</span>
        <span className="text-[9px] text-content-tertiary">{layers.length}</span>
        {hiddenCount > 0 && (
          <button
            onClick={() => setMapLayers(viewportId, layers.map(({ visible: _v, ...rest }) => rest))}
            className="ml-auto text-[9px] text-content-tertiary hover:text-foreground"
            title="Show every layer"
          >
            Show all
          </button>
        )}
        <button
          onClick={() => clearMapLayers(viewportId)}
          className={`${hiddenCount > 0 ? "" : "ml-auto "}text-[9px] text-content-tertiary hover:text-destructive-text`}
          title="Remove every layer from this map"
        >
          Remove all
        </button>
      </div>
      <div className="py-1">
        {layers.map((layer, idx) => (
          <MapLayerRow
            key={layer.datasetId}
            viewportId={viewportId}
            layer={layer}
            index={idx}
            count={layers.length}
            autoColor={autoColorOf(idx)}
          />
        ))}
      </div>
    </div>
  );
}

function MapLayerRow({
  viewportId,
  layer,
  index,
  count,
  autoColor,
}: {
  viewportId: string;
  layer: MapLayerV1;
  index: number;
  count: number;
  autoColor: readonly number[];
}) {
  const dsId = layer.datasetId;
  const [expanded, setExpanded] = useState(false);
  const removeMapLayer = useViewportStore((s) => s.removeMapLayer);
  const reorderMapLayer = useViewportStore((s) => s.reorderMapLayer);
  const updateMapLayer = useViewportStore((s) => s.updateMapLayer);
  const setMapLayerVisible = useViewportStore((s) => s.setMapLayerVisible);
  const soloMapLayer = useViewportStore((s) => s.soloMapLayer);

  // Same query (and cache entry) the map's layer provider reads.
  const { data } = useObjectData(dsId);
  const title = data?.metadata?.title || dsId.slice(0, 12);
  const columns = useMemo(() => {
    const features = (data?.data as GeoJSONFeatureCollection | undefined)?.features;
    const props = features?.[0]?.properties ?? {};
    return Object.keys(props).filter((c) => !HIDDEN_COLUMNS.has(c));
  }, [data]);

  const rawStyle = layer.style ?? "points";
  const { style: currentStyle, colorField, weightField } = parseLayerStyle(rawStyle);
  const isVisible = isLayerVisible(layer);
  const colorHex = layer.color ?? rgbToHex(autoColor);
  const name = `layer ${title}`;

  // Switching between points and boundaries keeps the layer's coloring;
  // the heatmap ignores it, so choosing heatmap drops it.
  const changeLayerStyle = (nextStyle: string) =>
    updateMapLayer(viewportId, dsId, {
      style: formatLayerStyle({
        style: nextStyle,
        colorField: nextStyle === "heatmap" ? undefined : colorField,
        weightField: nextStyle === "heatmap" ? weightField : undefined,
      }),
    });
  const changeColorField = (field: string) => {
    const style = currentStyle;
    updateMapLayer(viewportId, dsId, {
      style: formatLayerStyle({
        style: style === "heatmap" ? "points" : style,
        colorField: field || undefined,
      }),
    });
  };

  return (
    <div
      className={`px-2 py-1 hover:bg-muted/50 group/layer ${isVisible ? "" : "opacity-60"}`}
      data-map-layer-row={dsId}
      data-layer-visible={isVisible ? "true" : "false"}
      data-layer-color={layer.color ?? ""}
      data-layer-opacity={layer.opacity ?? ""}
      data-layer-width={layer.width ?? ""}
      data-layer-label={layer.labelField ?? ""}
      data-layer-style={rawStyle}
    >
      <div className="flex items-center gap-1.5">
        <input
          type="checkbox"
          checked={isVisible}
          onChange={(e) => setMapLayerVisible(viewportId, dsId, e.target.checked)}
          aria-label={`Show ${name}`}
          className="w-3 h-3 shrink-0 cursor-pointer accent-primary"
        />
        <input
          type="color"
          value={colorHex}
          onChange={(e) => updateMapLayer(viewportId, dsId, { color: e.target.value })}
          aria-label={`Color of ${name}`}
          title={colorField ? `Colored by ${colorField}; this color is the fallback` : "Layer color"}
          className="w-3.5 h-3.5 shrink-0 p-0 border-0 rounded-full cursor-pointer bg-transparent"
        />
        <span className="text-[10px] text-content-primary truncate flex-1 min-w-0" title={title}>
          {title}
        </span>
        <button
          onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}
          aria-label={`Style ${name}`}
          className="text-[9px] text-content-tertiary hover:text-foreground"
          title="Style"
        >
          ⚙
        </button>
        <button
          onClick={() => soloMapLayer(viewportId, dsId)}
          aria-label={`Show only ${name}`}
          className="text-[9px] text-content-tertiary hover:text-foreground"
          title="Hide all except this"
        >
          only
        </button>
        <button
          onClick={() => reorderMapLayer(viewportId, index, index - 1)}
          disabled={index === 0}
          aria-label={`Move ${name} up`}
          className="text-[9px] text-content-tertiary hover:text-foreground disabled:opacity-30"
          title="Move up (drawn earlier, below)"
        >
          ↑
        </button>
        <button
          onClick={() => reorderMapLayer(viewportId, index, index + 1)}
          disabled={index === count - 1}
          aria-label={`Move ${name} down`}
          className="text-[9px] text-content-tertiary hover:text-foreground disabled:opacity-30"
          title="Move down (drawn later, on top)"
        >
          ↓
        </button>
        <button
          onClick={() => removeMapLayer(viewportId, dsId)}
          aria-label={`Remove ${name}`}
          className="text-[9px] text-content-tertiary hover:text-destructive-text"
          title="Remove layer"
        >
          ✕
        </button>
      </div>
      {expanded && (
        <div className="mt-1 ml-5 grid grid-cols-[52px_1fr] items-center gap-x-2 gap-y-1 text-[9px] text-content-tertiary">
          <label htmlFor={`${viewportId}-${dsId}-style`}>Style</label>
          <select
            value={currentStyle}
            id={`${viewportId}-${dsId}-style`}
            onChange={(e) => changeLayerStyle(e.target.value)}
            className="bg-transparent text-content-secondary outline-none border border-subtle rounded px-1"
          >
            <option value="points">Points</option>
            <option value="heatmap">Heatmap</option>
            <option value="boundaries">Boundaries</option>
          </select>
          <label htmlFor={`${viewportId}-${dsId}-color-by`}>Color by</label>
          <select
            id={`${viewportId}-${dsId}-color-by`}
            value={colorField ?? ""}
            onChange={(e) => changeColorField(e.target.value)}
            className="bg-transparent text-content-secondary outline-none border border-subtle rounded px-1"
          >
            <option value="">One color</option>
            {columns.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <label htmlFor={`${viewportId}-${dsId}-label`}>Label</label>
          <select
            id={`${viewportId}-${dsId}-label`}
            value={layer.labelField ?? ""}
            onChange={(e) => updateMapLayer(viewportId, dsId, { labelField: e.target.value || null })}
            className="bg-transparent text-content-secondary outline-none border border-subtle rounded px-1"
          >
            <option value="">No labels</option>
            {columns.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <label htmlFor={`${viewportId}-${dsId}-opacity`}>Opacity</label>
          <input
            id={`${viewportId}-${dsId}-opacity`}
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={layer.opacity ?? 1}
            onChange={(e) => {
              const v = Number(e.target.value);
              updateMapLayer(viewportId, dsId, { opacity: v === 1 ? null : v });
            }}
          />
          <label htmlFor={`${viewportId}-${dsId}-width`}>Size</label>
          <input
            id={`${viewportId}-${dsId}-width`}
            type="range"
            min={MAP_LAYER_WIDTH_RANGE[0]}
            max={MAP_LAYER_WIDTH_RANGE[1]}
            step={1}
            value={layer.width ?? DEFAULT_WIDTH}
            onChange={(e) => updateMapLayer(viewportId, dsId, { width: Number(e.target.value) })}
          />
          {(layer.color || layer.opacity !== undefined || layer.width !== undefined) && (
            <button
              onClick={() =>
                updateMapLayer(viewportId, dsId, { color: null, opacity: null, width: null })
              }
              className="col-span-2 justify-self-start hover:text-foreground"
            >
              Reset color, opacity and size
            </button>
          )}
        </div>
      )}
    </div>
  );
}
