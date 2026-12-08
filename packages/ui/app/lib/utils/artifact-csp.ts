/**
 * Lock down the network for agent-authored artifact HTML.
 *
 * Artifact HTML renders in an opaque-origin sandboxed iframe (srcDoc +
 * sandbox="allow-scripts"), which blocks cookie/DOM access to the parent — but
 * NOT outbound network: a srcdoc iframe inherits the PARENT page's CSP, whose
 * connect-src allows AWS endpoints (see proxy.ts). Agent-authored content is
 * steerable by injected workspace data (OWASP LLM05), so an injected one-line
 * beacon could exfiltrate the report's own contents to an attacker-controlled
 * endpoint that matches the parent allowlist.
 *
 * Artifacts are self-contained by contract (inline CSS/JS, vendor scripts
 * inlined before render, images as data:/blob:), so they never need the
 * network. We therefore inject a document-level meta CSP that blocks every
 * external request — same posture as Claude Artifacts, which categorically
 * block external requests rather than filtering them.
 */

/** Every network fetch blocked; inline script/style and data images allowed. */
export const ARTIFACT_IFRAME_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; " +
  "img-src data: blob:; font-src data:;";

const CSP_META_TAG = `<meta http-equiv="Content-Security-Policy" content="${ARTIFACT_IFRAME_CSP}">`;

/**
 * Inject the artifact CSP meta tag into an HTML document string.
 *
 * Placed immediately after <head> when present (meta CSP must live in head);
 * otherwise prepended — the HTML parser hoists leading metadata into the
 * implicit head for fragment-style documents.
 */
export function withArtifactCsp(html: string): string {
  // \b after "head" keeps <head>/<head lang="en"> matching while excluding
  // <header> (whose "er" would otherwise be swallowed by [^>]*, injecting the
  // meta into the body where an http-equiv CSP is ignored — a silent no-op).
  const headMatch = html.match(/<head\b[^>]*>/i);
  if (headMatch && headMatch.index !== undefined) {
    const insertAt = headMatch.index + headMatch[0].length;
    return html.slice(0, insertAt) + CSP_META_TAG + html.slice(insertAt);
  }
  return CSP_META_TAG + html;
}
