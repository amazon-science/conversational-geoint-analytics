// Re-export from @fangorn/core — this file is a migration shim.

import type React from "react";

export type {
  StreamingEventType,
  StreamingEvent,
  ArtifactEvent,
  CitationEvent,
  ContentEvent,
  DocumentEvent,
  ErrorEvent,
  MetadataEvent,
  ReasoningEvent,
  ResponseEndEvent,
  ResponseStartEvent,
  StatusEvent,
  ToolCallEvent,
  ToolReturnEvent,
  UIActionEvent,
  WorkerStartEvent,
  WorkerEndEvent,
} from "@fangorn/core";

// Re-export ToolActivityEvent (virtual client-side event)
export type { ToolActivityEvent } from "@fangorn/core";

import type { StreamingEvent } from "@fangorn/core";

// Message part types (kept here for backward compatibility)
export type MessagePartType =
  | "text"
  | "image"
  | "document"
  | "system-prompt"
  | "tool-call"
  | "tool-return"
  | "retry-prompt"
  | "pointer"
  | "reasoning"
  | "citation";

export interface MessagePart {
  part_kind: MessagePartType;
}

export interface TextMessagePart extends MessagePart {
  part_kind: "text";
  content: string;
}

export interface ImageMessagePart extends MessagePart {
  part_kind: "image";
  pointer: string;
  mime_type: string;
  metadata?: Record<string, any>;
  timestamp?: string;
}

export interface DocumentMessagePart extends MessagePart {
  part_kind: "document";
  pointer: string;
  mime_type: string;
  title?: string;
  metadata?: Record<string, any>;
  timestamp?: string;
}

export interface SystemPromptMessagePart extends MessagePart {
  part_kind: "system-prompt";
  content: string;
  dynamic_ref?: string;
}

export interface ToolCallMessagePart extends MessagePart {
  part_kind: "tool-call";
  content: string;
  tool_name: string;
  tool_args: Record<string, any>;
  tool_id: string;
}

export interface ToolReturnMessagePart extends MessagePart {
  part_kind: "tool-return";
  content: string;
  tool_name: string;
  tool_id: string;
  result: any;
}

export interface RetryPromptMessagePart extends MessagePart {
  part_kind: "retry-prompt";
  content: string;
}

export interface PointerMessagePart extends MessagePart {
  part_kind: "pointer";
  content: string;
  pointer_type: "image" | "document";
  pointer: string;
  metadata?: Record<string, any>;
}

export interface ReasoningMessagePart extends MessagePart {
  part_kind: "reasoning";
  content: string;
  signature?: string;
}

export interface CitationMessagePart extends MessagePart {
  part_kind: "citation";
  content: string;
  document_id: string;
  text: string;
  page?: number;
  section?: string;
}

/**
 * Props interface for event renderer components.
 * This stays in the app because it depends on React.
 * The SDK equivalent is in @fangorn/plugins EventRendererProps.
 */
export interface EventRendererProps<
  T extends StreamingEvent = StreamingEvent,
> {
  event: T;
  events?: T[];
  isLatest?: boolean;
  className?: string;
  onAction?: (action: string, payload?: any) => void;
  children?: React.ReactNode;
  isGrouped?: boolean;
}
