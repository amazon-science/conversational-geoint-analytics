import type { ToolRenderer } from "./types";
import { executeScriptRenderer, executionStatusRenderer } from "./execution-card";
import { scheduleScriptRenderer } from "./schedule-card";
import { schemaViewerRenderer } from "./schema-viewer";
import { datasetListRenderer } from "./dataset-list";
import { datasetPersistedRenderer } from "./dataset-persisted";
import {
  toolErrorRenderer,
  deleteScriptRenderer,
} from "./simple-actions";

const renderers: ToolRenderer[] = [
  // Specific tool matchers first
  executeScriptRenderer,
  executionStatusRenderer,
  scheduleScriptRenderer,
  schemaViewerRenderer,
  datasetListRenderer,
  deleteScriptRenderer,
  // Generic matchers last
  toolErrorRenderer,
  datasetPersistedRenderer,
];

export function getToolRenderer(
  toolName: string,
  result: unknown,
): ToolRenderer | null {
  for (const renderer of renderers) {
    if (renderer.match(toolName, result)) return renderer;
  }
  return null;
}
