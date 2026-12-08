let requestSeq = 0;

/**
 * A fresh identity for each request to open something in a viewport.
 *
 * The values of a request alone cannot tell "the same request again" from "no
 * new request", so the viewport state carries one of these as well: re-opening
 * the same row, or the same document after going Back to the list, is then a
 * change the view can see.
 *
 * Not `crypto.randomUUID()`, which exists only in secure contexts (an `http://`
 * LAN address would throw); uniqueness within the page is all that is needed.
 */
export function nextRequestId(): string {
  requestSeq += 1;
  return `${Date.now().toString(36)}-${requestSeq}`;
}
