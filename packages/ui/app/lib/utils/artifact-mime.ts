import type { ArtifactKind, TextArtifactType } from '@/lib/store/chat-ui-slice';

/**
 * Map a document MIME type to the artifact renderer type.
 *
 * Mirrors ARTIFACT_MIME_TYPES on the backend (roots artifact storage) — the
 * set of MIME types SaveArtifact can persist.
 */
const MIME_TO_ARTIFACT_TYPE: Record<string, TextArtifactType> = {
  'text/markdown': 'markdown',
  'text/html': 'html',
  'text/plain': 'code',
  'image/svg+xml': 'svg',
};

/**
 * Source documents the artifacts viewport renders from the original bytes.
 * TIFF is excluded: browsers cannot render it natively.
 *
 * Mirrors VIEWABLE_DOCUMENT_MIME_TYPES in fangorn.heartwood.models.document, which is
 * exactly what Xylem's `open_document` action accepts.
 * packages/tests/architecture/test_ui_chunk_columns.py fails when the two
 * differ, so the agent is never told a file opened that the viewer can't render
 * (or refused one it can).
 */
const DOCUMENT_MIME_TYPES = new Set([
  'application/pdf',
  'image/png',
  'image/jpeg',
]);

export function isDocumentMime(mimeType: string | null | undefined): boolean {
  return DOCUMENT_MIME_TYPES.has(mimeType ?? '');
}

/**
 * The artifact `type` for a MIME type, together with the `mimeType` a document
 * needs. Returning the pair (not just a type) is what lets the compiler stop a
 * `document` artifact from being built without its MIME type: spread the result
 * into the artifact literal.
 */
export function artifactKindFromMime(
  mimeType: string | null | undefined,
): ArtifactKind {
  if (mimeType && isDocumentMime(mimeType)) {
    return { type: 'document', mimeType };
  }
  return {
    type: MIME_TO_ARTIFACT_TYPE[mimeType ?? ''] ?? 'markdown',
    mimeType: undefined,
  };
}
