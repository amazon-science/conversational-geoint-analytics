/**
 * Message and chat session types.
 */

import type { StreamingEventType } from "./streaming";

// ---------------------------------------------------------------------------
// Message parts
// ---------------------------------------------------------------------------

export type MessagePartKind =
    | "text"
    | "image"
    | "document"
    | "system-prompt"
    | "tool-call"
    | "tool-return"
    | "retry-prompt"
    | "pointer"
    | "reasoning"
    | "citation"
    | "error";

export interface MessagePartRequest {
    content: string;
    part_kind: MessagePartKind;
    metadata?: Record<string, unknown>;
    file_id?: string;
    user_id?: string;
    mime_type?: string;
    pointer?: string;
    title?: string;
    width?: number;
    height?: number;
    format?: string;
    page_count?: number;
    word_count?: number;
    error_type?: string;
    error_message?: string;
    error_details?: Record<string, unknown> | null;
    error_code?: string | null;
}

export interface MessagePart {
    content: string;
    part_kind: MessagePartKind;
    metadata?: Record<string, unknown>;
    timestamp: string;
    file_id?: string;
    user_id?: string;
    mime_type?: string;
    pointer?: string;
    title?: string;
    width?: number;
    height?: number;
    format?: string;
    page_count?: number;
    word_count?: number;
    error_type?: string;
    error_message?: string;
    error_details?: Record<string, unknown> | null;
    /** See ErrorEvent.error_code — persisted on error parts so a reload can
     *  still distinguish an unrecoverable session from a retryable turn. */
    error_code?: string | null;
}

// ---------------------------------------------------------------------------
// Message
// ---------------------------------------------------------------------------

export type MessageStatus =
    | "created"
    // Client-only: optimistic user message rendered at send time, before the
    // server's response_start assigns real message ids.
    | "sending"
    | "processing"
    | "streaming"
    | "complete"
    // Terminal: the execution was cancelled (response_end status
    // "cancelled"). Distinct from "complete" so the UI never presents a
    // user-stopped response as an optimistic completion (#615).
    | "cancelled"
    // Terminal: the model stopped short (max tokens, a guardrail, or a trailing
    // tool call), so the stored text is partial.
    | "incomplete"
    | "error";

export interface Message {
    message_id: string;
    chat_id: string;
    parent_id: string | null;
    kind: "request" | "response";
    parts: MessagePart[];
    timestamp: string;
    status: MessageStatus;
    eventType?: StreamingEventType;
    eventData?: Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// Generate request (SSE)
// ---------------------------------------------------------------------------

export interface GenerateRequest {
    task: string;
    chat_id: string;
    parent_id?: string | null;
    parts: MessagePart[];
    model_id: string;
    context?: unknown[] | null;
    persona_id?: string | null;
}

// ---------------------------------------------------------------------------
// Chat session
// ---------------------------------------------------------------------------

export interface ChatSession {
    chat_id: string;
    user_id: string;
    workspace_id: string;
    title: string;
    created_at: string;
    updated_at: string;
    status: string;
    messages: Message[];
    metadata: Record<string, unknown>;
    usage: Record<string, unknown>;
}

/**
 * Body of POST /chat (Entmoot's CreateChatRequest). The owner is the
 * authenticated principal and the workspace is the request's; the server
 * takes neither from the body.
 */
export interface CreateChatRequest {
    title?: string;
    metadata?: Record<string, unknown>;
}

/**
 * Query options of GET /chat; the user is the authenticated principal and the
 * workspace is the request's.
 */
export interface ListChatsOptions {
    /** Defaults server-side to "active". */
    status?: string;
    offset?: number;
}

/** Response of GET /chat (Entmoot's ChatListResponse). */
export interface ChatListResponse {
    chats: ChatSession[];
    total: number;
}

export interface UpdateChatRequest {
    title?: string | null;
    status?: string | null;
    metadata?: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Persona & prompt templates
// ---------------------------------------------------------------------------

export interface Persona {
    persona_id: string;
    name: string;
    description: string;
    prompt: string;
    scope?: "user" | "system";
    created_by?: string;
    created_at: string;
    updated_at: string;
}

export interface PromptTemplate {
    prompt_template_id: string;
    name: string;
    description: string;
    content: string;
    category: string;
    tags: string[];
    scope?: "user" | "system";
    created_by?: string;
    created_at: string;
    updated_at: string;
}
