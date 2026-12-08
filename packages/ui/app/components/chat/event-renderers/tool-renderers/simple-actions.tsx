import type { ToolRenderer } from "./types";

interface ErrorResult {
  error_code: string;
  message: string;
}

interface DeleteResult {
  deleted: boolean;
  script_id?: string;
}

function parseError(result: unknown): ErrorResult | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (o.error_code && o.message) return o as unknown as ErrorResult;
  return null;
}

function parseDelete(result: unknown): DeleteResult | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (o.deleted === true) return o as unknown as DeleteResult;
  return null;
}

function cleanErrorMessage(msg: string): string {
  let cleaned = msg
    .replace(/^Error:\s*/gi, "")
    .replace(/^Error executing tool \w+:\s*/i, "")
    .replace(/For further information visit https?:\/\/\S+/gi, "")
    .replace(/\[type=\w+,\s*input_value=\{[^}]*\},\s*input_type=\w+\]/gi, "")
    .replace(/\d+ validation error for \w+Arguments?\s*/i, (m) => m.trim() + ": ");

  // Take just the first meaningful line
  const lines = cleaned.split("\n").map((l) => l.trim()).filter(Boolean);
  if (lines.length > 0) cleaned = lines[0];

  // Simplify field-level errors
  cleaned = cleaned.replace(/(\w+)\.\w+\s+Field required/g, "Missing field: $1");
  cleaned = cleaned.replace(/Field required/g, "required field missing");

  return cleaned.trim();
}

export const toolErrorRenderer: ToolRenderer = {
  match: (_toolName, result) => parseError(result) !== null,

  summary: (_toolName, result) => {
    const err = parseError(result);
    if (!err) return "Error";
    return cleanErrorMessage(err.message);
  },

  detail: () => null,
};

export const deleteScriptRenderer: ToolRenderer = {
  match: (toolName, result) =>
    toolName.includes("DeleteScript") && parseDelete(result) !== null,

  summary: (_toolName, result) => {
    const d = parseDelete(result);
    return d?.script_id ? "Script deleted" : "Deleted";
  },

  detail: () => null,
};

