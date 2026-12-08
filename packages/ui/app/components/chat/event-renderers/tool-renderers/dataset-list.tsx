import type { ToolRenderer } from "./types";

export const datasetListRenderer: ToolRenderer = {
  match: (toolName) =>
    toolName.includes("ListWorkspaceDatasets") ||
    toolName.includes("ListWorkspaceObjects"),

  summary: (_toolName, result) => {
    const text = typeof result === "string" ? result : JSON.stringify(result || "");
    const match = text.match(/(\d+)\s*total/);
    if (match) return `${match[1]} datasets in workspace`;
    const lines = text.split("\n").filter((l) => l.trim().startsWith("- **"));
    if (lines.length > 0) return `${lines.length} datasets in workspace`;
    return "Datasets listed";
  },

  detail: (_toolName, result) => {
    const text = typeof result === "string" ? result : JSON.stringify(result || "");
    const lines = text.split("\n").filter((l) => l.trim().startsWith("- **"));

    if (lines.length === 0) return null;

    const datasets = lines.map((line) => {
      const titleMatch = line.match(/\*\*(.+?)\*\*/);
      const idMatch = line.match(/id:\s*([^\s)]+)/);
      const tableMatch = line.match(/table:\s*([^\]]+)/);
      return {
        title: titleMatch?.[1] || "Untitled",
        id: idMatch?.[1] || "",
        table: tableMatch?.[1] || "",
      };
    });

    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1 max-h-[200px] overflow-auto">
        {datasets.map((ds, i) => (
          <div key={i} className="flex items-center gap-2 py-0.5">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 flex-shrink-0" />
            <span className="text-content-primary font-medium flex-1 min-w-0 break-words">
              {ds.title}
            </span>
            {ds.table && (
              <span className="text-[9px] font-mono text-content-tertiary flex-shrink-0">
                {ds.table}
              </span>
            )}
          </div>
        ))}
      </div>
    );
  },
};
