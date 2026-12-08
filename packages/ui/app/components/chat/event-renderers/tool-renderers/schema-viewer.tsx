import type { LooseTabularInfo } from "@fangorn/core";

import type { ToolRenderer } from "./types";

interface SchemaResult {
  id: string;
  title?: string;
  table_name?: string;
  dimensions?: {
    spatial?: { crs?: string };
    temporal?: { time_range?: string[] };
    tabular?: LooseTabularInfo | null;
  };
}

function isSchemaResult(o: Record<string, unknown>): boolean {
  const dims = o.dimensions as Record<string, unknown> | undefined;
  if (!dims || typeof dims !== "object") return false;
  const tabular = dims.tabular as Record<string, unknown> | undefined;
  if (!tabular || typeof tabular !== "object") return false;
  return Array.isArray(tabular.columns);
}

function parse(result: unknown): SchemaResult | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (isSchemaResult(o)) return o as unknown as SchemaResult;
  return null;
}

export const schemaViewerRenderer: ToolRenderer = {
  match: (toolName) => toolName.includes("GetDatasetSchema") || toolName.includes("GetObjectSchema"),

  summary: (_toolName, result) => {
    const schema = parse(result);
    if (!schema) return "Schema retrieved";
    const title = schema.title || schema.table_name || "Dataset";
    const columns = schema.dimensions?.tabular?.columns;
    return `Schema: "${title}" — ${columns?.length || 0} columns`;
  },

  detail: (_toolName, result) => {
    const schema = parse(result);
    if (!schema) return null;
    const columns = schema.dimensions?.tabular?.columns;
    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1 max-h-[200px] overflow-auto">
        <div className="flex items-center gap-2">
          <span className="font-medium text-content-primary">{schema.title || "Dataset"}</span>
          {schema.dimensions?.spatial && (
            <span className="text-[9px] px-1.5 py-0.5 rounded-full bg-emerald-400/10 text-emerald-500">
              spatial
            </span>
          )}
          {schema.dimensions?.temporal && (
            <span className="text-[9px] px-1.5 py-0.5 rounded-full bg-blue-400/10 text-blue-500">
              temporal
            </span>
          )}
        </div>
        {schema.table_name && (
          <div className="text-content-tertiary font-mono text-[10px]">
            Table: {schema.table_name}
          </div>
        )}
        {columns && columns.length > 0 && (
          <table className="w-full text-[10px] mt-1">
            <thead>
              <tr className="text-content-tertiary border-b border-subtle">
                <th className="text-left py-0.5 pr-3 font-medium">Column</th>
                <th className="text-left py-0.5 font-medium">Type</th>
              </tr>
            </thead>
            <tbody>
              {columns.map((col) => (
                <tr key={col.name} className="border-b border-subtle/50">
                  <td className="py-0.5 pr-3 font-mono text-content-primary">{col.name}</td>
                  <td className="py-0.5 text-content-tertiary">{col.type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    );
  },
};
