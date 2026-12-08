/**
 * Single mapping from any error-carrying payload to the ErrorEvent field shape.
 *
 * Three call sites need this and used to each spell it out: `onErrorEvent`
 * (live streaming event), `updateMessageStatus` (persisted error part or message
 * metadata, on reload) and `convertPartToEvent` (persisted error part → timeline
 * event). Keeping them in lockstep by hand had already produced a real
 * divergence — `error_code` was `|| null` on one path and `?? undefined` on
 * another — so adding a field silently reached only some of them.
 *
 * Field names differ by source (`message` on events, `error_message` on parts,
 * `error` on loose error objects), so all spellings are accepted in precedence
 * order.
 */

/** ErrorEvent-shaped error fields. `error_code` is OMITTED rather than nulled
 *  when absent, matching `ErrorEvent.error_code?: string | undefined`. */
export interface ErrorEventFields {
  error_type: string;
  message: string;
  details: Record<string, unknown> | null;
  error_code?: string;
}

/**
 * Normalise an error payload into ErrorEvent fields.
 *
 * @param source - Streaming event, message part, or message metadata. Untyped
 *   because the three shapes only overlap loosely; missing keys fall through.
 * @param fallbackMessage - Used when the source carries no message text. Differs
 *   per call site, so it stays a parameter rather than a constant here.
 */
export function toErrorEventFields(
  source: Record<string, unknown> | null | undefined,
  fallbackMessage: string,
): ErrorEventFields {
  const s = source ?? {};

  const text =
    asString(s.message) ??
    asString(s.error_message) ??
    asString(s.error) ??
    asString(s.content) ??
    fallbackMessage;

  const code = asString(s.error_code);

  return {
    error_type: asString(s.error_type) ?? 'Error',
    message: text,
    details: asDetails(s.details) ?? asDetails(s.error_details) ?? null,
    ...(code ? { error_code: code } : {}),
  };
}

/** Non-empty strings only, so `''` falls through to the next candidate — the
 *  `||` behaviour every call site relied on. */
function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined;
}

function asDetails(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object'
    ? (value as Record<string, unknown>)
    : undefined;
}
