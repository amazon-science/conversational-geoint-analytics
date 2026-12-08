import { byteSize, rowCount, sizeIsBytes } from "@fangorn/core";
import type { LooseTabularInfo } from "@fangorn/core";
import { DatasetLink } from "./object-link";
import type { ToolRenderer } from "./types";

interface DatasetResult {
  id: string;
  title?: string;
  structure?: string;
  size?: number;
  dimensions?: {
    spatial?: { extent?: number[]; crs?: string };
    temporal?: { time_range?: string[] };
    tabular?: LooseTabularInfo | null;
  };
  source?: string;
  table_name?: string;
  table_format?: string;
}

function parse(result: unknown): DatasetResult | null {
  if (typeof result === "string") {
    try {
      const parsed = JSON.parse(result);
      if (parsed.id && (parsed.title || parsed.structure)) return parsed;
    } catch {
      return null;
    }
  }
  if (typeof result === "object" && result !== null) {
    const obj = result as Record<string, unknown>;
    if (obj.id && (obj.title || obj.structure)) return obj as unknown as DatasetResult;
  }
  return null;
}

/** `size` is one overloaded field: bytes for blob/unstructured content, else rows. */
function sizeText(ds: DatasetResult): string | null {
  if (ds.size == null) return null;
  return sizeIsBytes(ds)
    ? `${byteSize(ds).toLocaleString()} bytes`
    : `${rowCount(ds).toLocaleString()} rows`;
}

export const datasetPersistedRenderer: ToolRenderer = {
  match: (_toolName, result) => parse(result) !== null,

  summary: (_toolName, result) => {
    const ds = parse(result);
    if (!ds) return "Dataset persisted";
    const parts: string[] = [];
    if (ds.title) parts.push(`"${ds.title}"`);
    const size = sizeText(ds);
    if (size) parts.push(size);
    if (ds.structure) parts.push(ds.structure.toLowerCase());
    return parts.join(" — ") || "Dataset persisted";
  },

  detail: (_toolName, result) => {
    const ds = parse(result);
    if (!ds) return null;
    const columns = ds.dimensions?.tabular?.columns;
    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1">
        <div className="flex items-center gap-2">
          <span className="font-medium text-content-primary flex-1">{ds.title || "Untitled"}</span>
          {ds.structure && (
            <span className="text-[9px] px-1.5 py-0.5 rounded-full bg-accent/10 text-primary-text">
              {ds.structure.toLowerCase()}
            </span>
          )}
          <DatasetLink datasetId={ds.id} />
        </div>
        {sizeText(ds) && (
          <div className="text-content-secondary">{sizeText(ds)}</div>
        )}
        {columns && columns.length > 0 && (
          <div className="flex flex-wrap gap-1 mt-1">
            {columns.slice(0, 8).map((col) => (
              <span
                key={col.name}
                className="text-[9px] px-1.5 py-0.5 rounded bg-surface-tertiary text-content-secondary"
              >
                {col.name}
              </span>
            ))}
            {columns.length > 8 && (
              <span className="text-[9px] text-content-tertiary">
                +{columns.length - 8} more
              </span>
            )}
          </div>
        )}
      </div>
    );
  },
};
