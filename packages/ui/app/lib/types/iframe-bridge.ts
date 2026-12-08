/**
 * Security-critical types for the iframe viewport PostMessage bridge.
 *
 * All iframe communication is mediated through this protocol. The host
 * only processes messages matching the fangorn: prefix from allowlisted
 * origins. The iframe only receives messages targeted to its exact origin.
 */

// URL validation

const ALLOWED_PROTOCOLS = new Set(["https:", "http:"]);
const BLOCKED_PROTOCOLS = new Set(["javascript:", "data:", "file:", "blob:", "vbscript:"]);

export function isUrlSafe(url: string): boolean {
  if (url.startsWith("/") && !url.startsWith("//")) return true;
  try {
    const parsed = new URL(url);
    if (BLOCKED_PROTOCOLS.has(parsed.protocol)) return false;
    if (!ALLOWED_PROTOCOLS.has(parsed.protocol)) return false;
    if (parsed.hostname === "") return false;
    return true;
  } catch {
    return false;
  }
}

// Origin validation

export function isOriginMatch(origin: string, allowedOrigin: string): boolean {
  try {
    const originUrl = new URL(origin);
    const allowedUrl = new URL(allowedOrigin);

    if (originUrl.protocol !== allowedUrl.protocol) return false;

    if (originUrl.hostname === allowedUrl.hostname) return true;

    // Subdomain matching: allowed "https://grafana.internal" matches
    // "https://dashboards.grafana.internal" but NOT "https://evil-grafana.internal"
    const suffix = `.${allowedUrl.hostname}`;
    return originUrl.hostname.endsWith(suffix);
  } catch {
    return false;
  }
}

// Sandbox hardening

const ALLOWED_SANDBOX_TOKENS = new Set([
  "allow-scripts",
  "allow-same-origin",
  "allow-forms",
  "allow-popups",
  "allow-popups-to-escape-sandbox",
  "allow-downloads",
]);

const DANGEROUS_SANDBOX_TOKENS = new Set([
  "allow-top-navigation",
  "allow-top-navigation-by-user-activation",
  "allow-top-navigation-to-custom-protocols",
  "allow-modals",
  "allow-pointer-lock",
  "allow-presentation",
  "allow-orientation-lock",
  "allow-storage-access-by-user-activation",
]);

export const DEFAULT_SANDBOX = "allow-scripts allow-same-origin allow-forms";

export function sanitizeSandbox(requested: string | undefined): string {
  if (!requested) return DEFAULT_SANDBOX;

  const tokens = requested.split(/\s+/).filter(Boolean);
  const safe = tokens.filter(
    (t) => ALLOWED_SANDBOX_TOKENS.has(t) && !DANGEROUS_SANDBOX_TOKENS.has(t),
  );

  return safe.length > 0 ? safe.join(" ") : DEFAULT_SANDBOX;
}

// Message protocol

export type IFrameBridgeMessageType =
  | "fangorn:read"
  | "fangorn:navigate"
  | "fangorn:action"
  | "fangorn:context"
  | "fangorn:ack"
  | "fangorn:error";

const VALID_MESSAGE_TYPES = new Set<string>([
  "fangorn:read",
  "fangorn:navigate",
  "fangorn:action",
  "fangorn:context",
  "fangorn:ack",
  "fangorn:error",
]);

export interface IFrameBridgeMessage {
  type: IFrameBridgeMessageType;
  payload?: unknown;
}

export function isValidBridgeMessage(data: unknown): data is IFrameBridgeMessage {
  if (typeof data !== "object" || data === null) return false;
  const msg = data as Record<string, unknown>;
  if (typeof msg.type !== "string") return false;
  if (!VALID_MESSAGE_TYPES.has(msg.type)) return false;
  return true;
}

// Payload constraints

const MAX_CONTEXT_TEXT_LENGTH = 50_000;
const MAX_FORM_FIELDS = 200;
const MAX_ERROR_MESSAGE_LENGTH = 500;
const MAX_PAYLOAD_SIZE_BYTES = 512_000; // 500KB

export function isPayloadWithinBounds(data: unknown): boolean {
  try {
    const serialized = JSON.stringify(data);
    return serialized.length <= MAX_PAYLOAD_SIZE_BYTES;
  } catch {
    return false;
  }
}

export function sanitizeContextResponse(raw: unknown): IFrameContextResponse | null {
  if (typeof raw !== "object" || raw === null) return null;
  const obj = raw as Record<string, unknown>;

  const url = typeof obj.url === "string" ? obj.url.slice(0, 2048) : "";
  const title = typeof obj.title === "string" ? obj.title.slice(0, 500) : "";
  const text =
    typeof obj.text === "string"
      ? obj.text.slice(0, MAX_CONTEXT_TEXT_LENGTH)
      : undefined;

  let formFields: IFrameContextResponse["formFields"];
  if (Array.isArray(obj.formFields)) {
    formFields = obj.formFields
      .slice(0, MAX_FORM_FIELDS)
      .filter(
        (f): f is { name: string; value: string; type: string } =>
          typeof f === "object" &&
          f !== null &&
          typeof f.name === "string" &&
          typeof f.value === "string" &&
          typeof f.type === "string",
      )
      .map((f) => ({
        name: f.name.slice(0, 200),
        value: f.value.slice(0, 2000),
        type: f.type.slice(0, 50),
      }));
  }

  return { url, title, text, formFields };
}

export function sanitizeErrorMessage(raw: unknown): string {
  if (typeof raw !== "object" || raw === null) return "Unknown error";
  const obj = raw as Record<string, unknown>;
  if (typeof obj.message !== "string") return "Unknown error";
  return obj.message.slice(0, MAX_ERROR_MESSAGE_LENGTH);
}

// Rate limiting

export class MessageRateLimiter {
  private timestamps: number[] = [];
  private readonly maxMessages: number;
  private readonly windowMs: number;

  constructor(maxMessages = 30, windowMs = 1000) {
    this.maxMessages = maxMessages;
    this.windowMs = windowMs;
  }

  allow(): boolean {
    const now = Date.now();
    this.timestamps = this.timestamps.filter((t) => now - t < this.windowMs);
    if (this.timestamps.length >= this.maxMessages) return false;
    this.timestamps.push(now);
    return true;
  }

  reset(): void {
    this.timestamps = [];
  }
}

// State types

export interface IFrameState {
  url?: string;
  title?: string;
  sandbox?: string;
  allowedOrigins?: string[];
  bridgeEnabled?: boolean;
  identityRequired?: boolean;
  lastContext?: IFrameContextResponse;
}

export interface IFrameContextResponse {
  url: string;
  title: string;
  text?: string;
  formFields?: Array<{ name: string; value: string; type: string }>;
}

export interface IFrameReadRequest {
  type: "fangorn:read";
  payload?: { selector?: string };
}

export interface IFrameNavigateRequest {
  type: "fangorn:navigate";
  payload: { url: string };
}

export interface IFrameActionRequest {
  type: "fangorn:action";
  payload: {
    action: "click" | "fill" | "submit" | "toggle";
    selector: string;
    value?: string;
  };
}
