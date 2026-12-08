/**
 * UUID generation that works in insecure contexts.
 *
 * `crypto.randomUUID` is only exposed in secure contexts (https:// or
 * localhost). Review/CI environments serve the app over plain HTTP on an ELB
 * hostname, where it is undefined — calling it there throws a TypeError and
 * kills the whole flow (e.g. sendMessage never reached submitExecution, so
 * every agent chat silently produced nothing). Always go through this helper
 * instead of `crypto.randomUUID` directly.
 */

/**
 * Generate a v4 UUID string.
 *
 * Prefers `crypto.randomUUID`, falls back to building a v4 UUID from
 * `crypto.getRandomValues` (available in insecure contexts).
 */
export function generateUUID(): string {
    if (typeof crypto !== "undefined" && crypto.randomUUID) {
        return crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    // Per RFC 4122 §4.4: version 4, variant 10xx.
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0"));
    return (
        hex.slice(0, 4).join("") +
        "-" +
        hex.slice(4, 6).join("") +
        "-" +
        hex.slice(6, 8).join("") +
        "-" +
        hex.slice(8, 10).join("") +
        "-" +
        hex.slice(10, 16).join("")
    );
}
