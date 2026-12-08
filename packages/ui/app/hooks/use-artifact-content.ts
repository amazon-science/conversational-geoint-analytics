"use client";

import { useState, useEffect, useCallback } from "react";

const MAX_RETRIES = 3;

interface Artifact {
  id: string;
  persisted?: boolean;
  content: string;
  type?: string;
}

interface FangornClient {
  xylem: {
    getDocumentContent: (id: string) => Promise<{ content?: string | null } | null>;
  };
}

interface UseArtifactContentReturn {
  loading: boolean;
  loadError: boolean;
  /** The object holds opaque bytes — it has no text content to render, ever. */
  isBinary: boolean;
  handleRetry: () => void;
}

/**
 * True when the server refused because the object is not text (HTTP 415).
 *
 * Distinguished from every other failure because it is a verdict rather than a
 * hiccup: Xylem answers 415 for a BLOB, so retrying spends three requests with
 * backoff to arrive at the same refusal and then reports it as "failed to
 * load" — a bug from the user's side, when the object is merely binary.
 */
function isUnsupportedMediaType(e: unknown): boolean {
  return (
    !!e &&
    typeof e === "object" &&
    "status" in e &&
    (e as { status: number }).status === 415
  );
}

/**
 * Lazy-loads content for persisted artifacts with exponential backoff retry.
 *
 * Returns loading state, whether all retries have been exhausted, whether the
 * object turned out to be binary, and a retry callback that resets the counter.
 */
export function useArtifactContent({
  artifact,
  client,
  updateArtifact,
}: {
  artifact: Artifact;
  client: FangornClient;
  updateArtifact: (id: string, updates: { content: string }) => void;
}): UseArtifactContentReturn {
  const [retryCount, setRetryCount] = useState(0);
  const [isBinary, setIsBinary] = useState(false);

  // Both verdicts are about one artifact, so neither may outlive it: this
  // component is reused across artifacts rather than remounted, and a sticky
  // "binary" or exhausted retry count would be applied to the next one opened.
  //
  // Adjusted during render rather than in an effect — React's documented way to
  // reset state when a prop changes. An effect would render one frame under the
  // previous artifact's verdict first, which for a binary→text switch is a
  // visible flash of the download prompt on a readable artifact.
  const [loadedId, setLoadedId] = useState(artifact.id);
  if (loadedId !== artifact.id) {
    setLoadedId(artifact.id);
    setRetryCount(0);
    setIsBinary(false);
  }

  const loadError = retryCount >= MAX_RETRIES;
  // A source document (PDF/image) has no text body to fetch; it is rendered
  // from its bytes via the presigned download, so asking for /content would
  // only earn a 415.
  const needsLoad =
    !!artifact.persisted &&
    artifact.type !== "document" &&
    !artifact.content &&
    !loadError &&
    !isBinary;

  useEffect(() => {
    if (!needsLoad) return;
    let cancelled = false;
    const delay = retryCount > 0 ? 1000 * 2 ** (retryCount - 1) : 0;
    const timer = setTimeout(() => {
      client.xylem
        .getDocumentContent(artifact.id)
        .then((doc) => {
          const content = doc?.content ?? null;
          if (!cancelled && content) {
            updateArtifact(artifact.id, { content });
          } else if (!cancelled) {
            setRetryCount((c) => c + 1);
          }
        })
        .catch((e: unknown) => {
          if (cancelled) return;
          if (isUnsupportedMediaType(e)) setIsBinary(true);
          else setRetryCount((c) => c + 1);
        });
    }, delay);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [artifact.id, client, needsLoad, retryCount, updateArtifact]);

  const loading = Boolean(needsLoad) && !loadError;

  const handleRetry = useCallback(() => {
    setRetryCount(0);
    setIsBinary(false);
  }, []);

  return { loading, loadError, isBinary, handleRetry };
}
