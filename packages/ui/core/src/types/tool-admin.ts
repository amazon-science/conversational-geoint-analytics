/**
 * Platform tool-control administration types (Entmoot admin/tools routes).
 *
 * Types sourced from `generated/entmoot.d.ts`. The helper functions and bounds
 * mirror the server-side request validation in
 * `entmoot/domain/models/tool_controls.py`, so client-side validation rejects
 * exactly what the API would reject.
 */

import type { components } from "./generated/entmoot";

/**
 * The server fills every field of a settings response (including the maps and
 * `rate_limit_defaults`), but openapi-typescript marks server-defaulted fields
 * optional, so they are required here: a response never omits them.
 */
export type ToolControlSettings = Required<
    components["schemas"]["ToolControlSettings"]
>;
/**
 * `server_rate_limits` / `tool_rate_limits` are retain-on-omit: leave one out
 * to keep the stored map, send `{}` to clear it.
 */
export type ToolControlUpdateRequest =
    components["schemas"]["ToolControlUpdateRequest"];
export type ToolRateLimit = components["schemas"]["ToolRateLimit"];
export type ToolRateLimitDefaults =
    components["schemas"]["ToolRateLimitDefaults"];

/** Smallest per-user calls-per-minute the API accepts. */
export const MIN_CALLS_PER_MINUTE = 1;

/** Largest per-user calls-per-minute the API accepts. */
export const MAX_CALLS_PER_MINUTE = 10_000_000;

/** The name the tool-control API and the gateway use: `server-id_ToolName`. */
export function qualifiedToolName(serverId: string, toolName: string): string {
    return `${serverId}_${toolName}`;
}

/** True when `value` is an integer within the API's accepted range. */
export function isValidCallsPerMinute(value: number): boolean {
    return (
        Number.isInteger(value) &&
        value >= MIN_CALLS_PER_MINUTE &&
        value <= MAX_CALLS_PER_MINUTE
    );
}
