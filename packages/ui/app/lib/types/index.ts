// Central type definitions — migration shim.
// Domain types re-exported from @fangorn/core, UI types remain local.

export * from "./auth-types";
export * from "./ui-types";
export * from "./message-types";

export type {
  ChatSession,
  CreateChatRequest,
  UpdateChatRequest,
  Persona,
  PromptTemplate,
} from "@fangorn/core";

// Keep the WSGenerateResponse type locally (not in SDK)
export type WSGenerateResponse = Record<string, unknown>;

// Persona request types (app-specific, not in SDK)
export interface CreatePersonaRequest {
  name: string;
  description: string;
  prompt: string;
  scope?: "user" | "system";
}

export interface UpdatePersonaRequest {
  name?: string;
  description?: string;
  prompt?: string;
  scope?: "user" | "system";
}

export interface ListPersonasResponse {
  personas: import("@fangorn/core").Persona[];
  last_evaluated_key: unknown;
}

// Prompt template request types (app-specific, not in SDK)
export interface CreatePromptTemplateRequest {
  name: string;
  description: string;
  content: string;
  category: string;
  tags?: string[];
  scope?: "user" | "system";
}

export interface UpdatePromptTemplateRequest {
  name?: string;
  description?: string;
  content?: string;
  category?: string;
  tags?: string[];
  scope?: "user" | "system";
}

export interface ListPromptTemplatesResponse {
  prompt_templates: import("@fangorn/core").PromptTemplate[];
  last_evaluated_key: unknown;
}
