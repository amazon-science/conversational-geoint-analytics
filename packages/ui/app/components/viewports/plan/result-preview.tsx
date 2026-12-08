"use client";

import { useDatasetPreview } from "./use-plans";

/**
 * Shows the ACTUAL rows a run produced, not just the dataset's name.
 *
 * "Datasets produced: SQL Query Result" tells an analyst nothing — they want to
 * see the numbers. This renders a compact preview table of the selected output
 * dataset. Formatting only: the rows come from xylem's dataset-data endpoint
 * exactly as stored.
 */

const MAX_PREVIEW_ROWS = 10;
const MAX_PREVIEW_COLS = 6;

/** Normalize either shape the data endpoint returns into plain row objects. */
function toRows(data: unknown): Record<string, unknown>[] {
  if (Array.isArray(data)) return data as Record<string, unknown>[];
  // Spatial datasets come back as a GeoJSON FeatureCollection — preview the
  // feature properties (the attribute table), which is what reads as "results".
  const features = (data as { features?: unknown })?.features;
  if (Array.isArray(features)) {
    return features.map((f) => {
      const props = (f as { properties?: Record<string, unknown> })?.properties;
      return props && typeof props === "object" ? props : {};
    });
  }
  return [];
}

/** Render a cell value compactly — numbers/strings inline, objects as JSON. */
function cell(value: unknown): string {
  if (value == null) return "—";
  if (typeof value === "number") {
    // Trim float noise (e.g. 3.0000000001) without lying about precision.
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  }
  if (typeof value === "string" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

export function ResultPreview({ datasetId }: { datasetId: string }) {
  const { data, isLoading, error } = useDatasetPreview(datasetId);

  if (isLoading) {
    return <p className="text-[10px] text-content-tertiary">Loading result…</p>;
  }
  if (error) {
    return (
      <p className="text-[10px] text-content-tertiary">
        Could not load this result.
      </p>
    );
  }

  const rows = toRows(data?.data);
  if (rows.length === 0) {
    return (
      <p className="text-[10px] text-content-tertiary">
        This output has no rows to preview.
      </p>
    );
  }

  // Column order follows the first row's keys — the dataset's own column order.
  const columns = Object.keys(rows[0]).slice(0, MAX_PREVIEW_COLS);
  const shown = rows.slice(0, MAX_PREVIEW_ROWS);
  const total = data?.pagination?.count ?? rows.length;
  const hiddenCols = Object.keys(rows[0]).length - columns.length;

  return (
    <div className="space-y-0.5">
      <div className="border border-subtle rounded overflow-x-auto">
        <table className="w-full text-[10px]">
          <thead>
            <tr className="border-b border-subtle bg-surface">
              {columns.map((c) => (
                <th
                  key={c}
                  className="px-1.5 py-1 text-left font-medium text-content-tertiary whitespace-nowrap"
                >
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, i) => (
              <tr key={i} className="border-b border-subtle last:border-b-0">
                {columns.map((c) => (
                  <td
                    key={c}
                    className="px-1.5 py-0.5 font-mono text-content-secondary whitespace-nowrap"
                  >
                    {cell(row[c])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-[9px] text-content-tertiary">
        {shown.length === total
          ? `${total} row${total === 1 ? "" : "s"}`
          : `first ${shown.length} of ${total} rows`}
        {hiddenCols > 0 ? ` · +${hiddenCols} more column${hiddenCols === 1 ? "" : "s"}` : ""}
      </p>
    </div>
  );
}
