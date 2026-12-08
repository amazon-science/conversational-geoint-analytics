export interface ToolRenderer {
  match: (toolName: string, result: unknown) => boolean;
  summary: (toolName: string, result: unknown) => string;
  detail: (toolName: string, result: unknown) => React.ReactNode;
}
