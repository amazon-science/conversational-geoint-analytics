"use client";

import { useEffect } from "react";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";
import { useFangorn } from "@fangorn/react";
import { artifactKindFromMime, isDocumentMime } from "@/lib/utils/artifact-mime";

// The set of MIME types SaveArtifact can persist (mirrors the backend's
// ARTIFACT_MIME_TYPES). A missing mime on a non-structured object is
// tolerated as markdown; anything else is not an artifact.
const ARTIFACT_MIMES = new Set([
  "text/markdown",
  "text/html",
  "text/plain",
  "image/svg+xml",
]);

/**
 * A new `requestId` re-runs this for the same objectId. Opening an object the
 * reader had already left (Back to the list) is a new request, and the viewport
 * must come back to the detail view even though nothing else changed.
 *
 * When the artifacts viewport is opened with an objectId (e.g., from
 * "Open Artifact" in explorer), this hook injects the object into the
 * artifact store and activates it.
 *
 * Only genuine artifacts qualify: non-structured objects with an artifact
 * MIME type, or an uploaded source document (PDF/PNG/JPEG) the viewport can
 * render from its bytes. Structured datasets (parquet) and other binary
 * blobs reaching this hook — e.g. a stale objectId carried into the
 * artifacts viewport — must be rejected, not coerced to markdown: rendering
 * a dataset ref through the markdown viewer produces garbage.
 */
export function useOpenArtifact(
  objectId: string | undefined,
  setViewMode: (mode: "list" | "detail") => void,
  requestId?: string,
) {
  const client = useFangorn();
  const allArtifacts = useChatUIStore((s) => s.artifacts);
  const addArtifact = useChatUIStore((s) => s.addArtifact);
  const setActiveArtifactId = useChatUIStore((s) => s.setActiveArtifactId);

  useEffect(() => {
    if (!objectId) return;
    const exists = allArtifacts.some((a) => a.id === objectId);
    if (exists) {
      setActiveArtifactId(objectId);
      setViewMode("detail");
      return;
    }
    client.xylem.getWorkspaceObject(objectId).then((meta) => {
      if (!meta) return;
      const isDocument =
        meta.structure !== "structured" &&
        (meta.mime_type == null ||
          ARTIFACT_MIMES.has(meta.mime_type) ||
          isDocumentMime(meta.mime_type));
      if (!isDocument) {
        console.warn(
          `[ArtifactsViewport] Object ${objectId} is not an artifact ` +
            `(structure=${meta.structure}, mime=${meta.mime_type}) — refusing to inject`,
        );
        return;
      }
      addArtifact({
        id: objectId,
        title: meta.title || "Untitled",
        content: "",
        // type and mimeType travel together: a document keeps its MIME type
        // (the viewer picks pdf.js or <img> from it), text types need none.
        ...artifactKindFromMime(meta.mime_type),
        version: 1,
        persisted: true,
      });
      setActiveArtifactId(objectId);
      setViewMode("detail");
    }).catch((e) => console.error("[ArtifactsViewport] Failed to load artifact:", e));
  }, [objectId, requestId]); // eslint-disable-line react-hooks/exhaustive-deps
}
