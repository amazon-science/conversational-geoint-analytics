import { create } from "zustand";

/** Artifacts the model authors as text and the viewport renders from `content`. */
export type TextArtifactType = "markdown" | "html" | "code" | "svg";

interface ArtifactBase {
  id: string;
  title: string;
  content: string;
  language?: string;
  version: number;
  persisted: boolean;
  chatId?: string;
  messageId?: string;
}

export interface TextArtifact extends ArtifactBase {
  type: TextArtifactType;
  mimeType?: undefined;
}

/**
 * An uploaded PDF/PNG/JPEG, rendered from its original bytes. The viewer picks
 * pdf.js or <img> from `mimeType`, so it is required here: a document without
 * one would silently fall back to a PDF and show a PNG as "Could not open PDF".
 */
export interface DocumentArtifact extends ArtifactBase {
  type: "document";
  mimeType: string;
}

export type Artifact = TextArtifact | DocumentArtifact;

/**
 * The `type` / `mimeType` pair of an artifact, which must be set together.
 * Spread it into an artifact literal instead of writing the two fields apart.
 */
export type ArtifactKind =
  | { type: TextArtifactType; mimeType: undefined }
  | { type: "document"; mimeType: string };

/** Fields an in-place update may change; the kind (type + mimeType) is fixed. */
export type ArtifactUpdate = Partial<Omit<ArtifactBase, "id">>;

/** The kind an artifact already has, to carry over onto a merged copy. */
function kindOf(artifact: Artifact): ArtifactKind {
  return artifact.type === "document"
    ? { type: "document", mimeType: artifact.mimeType }
    : { type: artifact.type, mimeType: undefined };
}

// Which conversation is open is NOT stored here — it lives in the chat
// viewport's own layout state (see lib/store/open-chat.ts). A second copy here
// was never written, so everything reading it saw null.
interface ChatUIState {
  floatingChatOpen: boolean;
  artifacts: Artifact[];
  activeArtifactId: string | null;
  toggleFloatingChat: () => void;
  openFloatingChat: () => void;
  closeFloatingChat: () => void;
  addArtifact: (artifact: Artifact) => void;
  upsertArtifactStub: (artifact: Artifact) => void;
  updateArtifact: (id: string, updates: ArtifactUpdate) => void;
  setActiveArtifactId: (id: string | null) => void;
  clearArtifacts: () => void;
  clearChatState: () => void;
}

export const useChatUIStore = create<ChatUIState>((set) => ({
  floatingChatOpen: false,
  artifacts: [],
  activeArtifactId: null,
  toggleFloatingChat: () =>
    set((s) => ({ floatingChatOpen: !s.floatingChatOpen })),
  openFloatingChat: () => set({ floatingChatOpen: true }),
  closeFloatingChat: () => set({ floatingChatOpen: false }),
  addArtifact: (artifact) =>
    set((s) => {
      // Deduplicate: if artifact with same ID exists, update it instead.
      // A live update arriving with content: "" intentionally clears loaded
      // content so the viewer re-fetches the regenerated body from Xylem.
      const exists = s.artifacts.some((a) => a.id === artifact.id);
      if (exists) {
        return {
          // The incoming artifact wins wholesale, including its kind, so a
          // stale mimeType from an earlier document never lingers on text.
          artifacts: s.artifacts.map((a) =>
            a.id === artifact.id ? { ...a, ...artifact, ...kindOf(artifact) } : a,
          ),
          activeArtifactId: s.activeArtifactId ?? artifact.id,
        };
      }
      return {
        artifacts: [...s.artifacts, artifact],
        activeArtifactId: s.activeArtifactId ?? artifact.id,
      };
    }),
  upsertArtifactStub: (artifact) =>
    set((s) => {
      // Idempotent stub upsert for hydration/replay paths, which re-run on
      // every workspace or chat navigation. Unlike addArtifact, a stub must
      // never clobber lazy-loaded content or a known language — it only
      // fills gaps and refreshes identity fields.
      const existing = s.artifacts.find((a) => a.id === artifact.id);
      if (existing) {
        return {
          artifacts: s.artifacts.map((a) =>
            a.id === artifact.id
              ? {
                  ...a,
                  title: artifact.title,
                  ...kindOf(artifact),
                  persisted: a.persisted || artifact.persisted,
                  chatId: a.chatId ?? artifact.chatId,
                  messageId: a.messageId ?? artifact.messageId,
                  language: a.language ?? artifact.language,
                }
              : a,
          ),
        };
      }
      return {
        artifacts: [...s.artifacts, artifact],
        activeArtifactId: s.activeArtifactId ?? artifact.id,
      };
    }),
  updateArtifact: (id, updates) =>
    set((s) => ({
      artifacts: s.artifacts.map((a) => (a.id === id ? { ...a, ...updates } : a)),
    })),
  setActiveArtifactId: (id) => set({ activeArtifactId: id }),
  clearArtifacts: () => set({ artifacts: [], activeArtifactId: null }),
  clearChatState: () => set({ activeArtifactId: null, artifacts: [] }),
}));
