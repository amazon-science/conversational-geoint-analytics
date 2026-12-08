/**
 * Contract for lib/utils/artifact-mime.ts:
 *
 * - artifactKindFromMime returns the artifact's `type` TOGETHER with the
 *   `mimeType` a document needs: text MIME types map to their renderer (and
 *   carry no mimeType), uploaded source documents (PDF, PNG, JPEG) map to
 *   "document" with their own mimeType, and anything unknown or missing maps
 *   to "markdown". Returning the pair is what lets the compiler refuse a
 *   document artifact built without its MIME type.
 * - isDocumentMime is true only for the source-document types the browser can
 *   render. TIFF is excluded (browsers cannot display it).
 */
import { artifactKindFromMime, isDocumentMime } from '@/lib/utils/artifact-mime';

describe('artifactKindFromMime', () => {
  it.each([
    ['text/markdown', 'markdown'],
    ['text/html', 'html'],
    ['text/plain', 'code'],
    ['image/svg+xml', 'svg'],
    ['image/tiff', 'markdown'],
    ['application/octet-stream', 'markdown'],
    [null, 'markdown'],
    [undefined, 'markdown'],
  ])('%s -> text artifact %s, with no mimeType', (mime, type) => {
    expect(artifactKindFromMime(mime)).toEqual({ type, mimeType: undefined });
  });

  it.each(['application/pdf', 'image/png', 'image/jpeg'])(
    '%s -> a document that carries its own mimeType',
    (mime) => {
      expect(artifactKindFromMime(mime)).toEqual({
        type: 'document',
        mimeType: mime,
      });
    },
  );
});

describe('isDocumentMime', () => {
  it.each(['application/pdf', 'image/png', 'image/jpeg'])('accepts %s', (m) => {
    expect(isDocumentMime(m)).toBe(true);
  });

  it.each(['image/tiff', 'image/svg+xml', 'text/html', null, undefined])(
    'rejects %s',
    (m) => {
      expect(isDocumentMime(m)).toBe(false);
    },
  );
});
