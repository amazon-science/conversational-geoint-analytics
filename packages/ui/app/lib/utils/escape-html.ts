const HTML_ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
};

/**
 * Escape a string for interpolation into HTML text or a quoted attribute.
 *
 * Use wherever untrusted text (query parameters, dataset properties) is
 * built into an HTML string that ends up in `innerHTML` or a `text/html`
 * response; without it, markup in the value is parsed as markup.
 */
export function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}
