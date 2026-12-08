/**
 * Whether a navigation took the browser off the app under test.
 *
 * A signed-in page never leaves the app's origin on its own; when it does, the
 * app has sent it to the IdP because the session is gone. Non-HTTP URLs
 * (`about:blank` before the first navigation, `chrome-error://`) are not a
 * departure: their origin is `null`, not another site.
 */
export function isOffApp(url: URL, appOrigin: string): boolean {
  return (
    (url.protocol === 'http:' || url.protocol === 'https:') &&
    url.origin !== appOrigin
  );
}
