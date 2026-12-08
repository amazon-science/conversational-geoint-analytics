"use client";

import type { CategoryColorScale } from "@/lib/map/category-colors";

export interface MapLegendLayer {
  datasetId: string;
  /** Short name shown above the layer's entries. */
  label: string;
  scale: CategoryColorScale;
}

/**
 * Legend for the map's colored layers: one block per layer colored by a
 * column, each value with its swatch and feature count.
 */
export function MapLegend({ layers }: { layers: MapLegendLayer[] }) {
  if (layers.length === 0) return null;
  return (
    <div
      role="region"
      aria-label="Map legend"
      className="absolute bottom-8 right-2 z-10 max-h-[45%] max-w-[220px] overflow-y-auto rounded-[3px] bg-card/90 px-2 py-1.5 shadow-sm backdrop-blur-sm space-y-2"
    >
      {layers.map(({ datasetId, label, scale }) => (
        <div key={datasetId}>
          <div className="truncate text-[10px] font-medium text-content-primary" title={`${label} · ${scale.field}`}>
            {scale.field}
            <span className="ml-1 font-normal text-content-tertiary">{label}</span>
          </div>
          <ul className="mt-0.5 space-y-0.5">
            {scale.legend.map((entry) => (
              <li
                key={`${entry.kind}:${entry.label}`}
                className="flex items-center gap-1.5 text-[10px] text-content-secondary"
              >
                <span
                  aria-hidden="true"
                  className="inline-block h-2.5 w-2.5 shrink-0 rounded-full border border-subtle"
                  style={{
                    backgroundColor: `rgba(${entry.color[0]},${entry.color[1]},${entry.color[2]},${(entry.color[3] / 255).toFixed(2)})`,
                  }}
                />
                <span className={`truncate flex-1 min-w-0 ${entry.kind === "value" ? "" : "italic"}`} title={entry.label}>
                  {entry.label}
                </span>
                <span className="font-mono text-content-tertiary">{entry.count.toLocaleString()}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
