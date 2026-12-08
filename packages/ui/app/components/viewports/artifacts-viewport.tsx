"use client";

import { useState, useRef, useCallback, useMemo } from "react";
import {
  FileText,
  Code,
  Code2,
  Globe,
  Copy,
  Check,
  Loader2,
  Pencil,
  Eye,
  Type,
  Bold,
  Italic,
  List,
  Heading1,
  Plus,
  X,
  ChevronRight,
  ChevronDown,
  Database,
  ZoomIn,
  ZoomOut,
  Scan,
  Image,
  Download,
} from "lucide-react";
import { marked } from "marked";
import DOMPurify from "dompurify";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useChatUIStore, type Artifact } from "@/lib/store/chat-ui-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { resolveOpenChatId, UNSENT_CHAT_ID } from "@/lib/store/open-chat";
import { Markdown } from "@/components/ui/markdown";
import { useFangorn } from "@fangorn/react";
import { useArtifactContent } from "@/hooks/use-artifact-content";
import { stripEnclosingFence } from "@/lib/utils/strip-enclosing-fence";
import { withArtifactCsp } from "@/lib/utils/artifact-csp";
import { rewriteCdnUrls } from "@/lib/utils/rewrite-cdn-urls";
import { useOpenArtifact } from "@/hooks/use-open-artifact";
import { useInlinedVendorHtml } from "@/hooks/use-inlined-vendor-html";
import { useDatasetLineage } from "@/hooks/use-dataset-lineage";
import { EntityList, EntityListBadge } from "@/components/ui/entity-list";
import { DetailHeader, DetailHeaderAction } from "@/components/ui/detail-header";
import { DocumentArtifactView } from "@/components/viewports/document/document-artifact-view";

type EditorMode = "raw" | "rich" | "preview";

const _COPIED_MS = 2000;

/** Copy `text`, showing the check mark only once the write succeeded. */
async function copyToClipboard(
  text: string,
  setCopied: (copied: boolean) => void,
): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    // Permission denied or an insecure context: leave the copy icon as is.
    console.error("Failed to copy artifact", err);
    return;
  }
  setCopied(true);
  setTimeout(() => setCopied(false), _COPIED_MS);
}

function RichEditor({
  content,
  editorRef,
}: {
  content: string;
  editorRef: React.RefObject<HTMLDivElement | null>;
}) {
  const html = useMemo(() => {
    try {
      return DOMPurify.sanitize(marked.parse(content, { async: false }) as string);
    } catch {
      return content;
    }
  }, [content]);

  return (
    <div
      ref={editorRef}
      contentEditable
      suppressContentEditableWarning
      className="flex-1 overflow-auto px-5 py-4 text-[12px] leading-relaxed text-foreground outline-none prose prose-sm dark:prose-invert max-w-none [&_h1]:text-[16px] [&_h2]:text-[14px] [&_h3]:text-[13px] [&_pre]:bg-secondary [&_pre]:rounded [&_pre]:p-2 [&_pre]:text-[11px]"
      dangerouslySetInnerHTML={{ __html: html }}
      spellCheck
    />
  );
}

function ArtifactEditor({
  artifact,
  onBack,
}: {
  artifact: Artifact;
  onBack: () => void;
}) {
  const editorRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [mode, setMode] = useState<EditorMode>("raw");
  const [draft, setDraft] = useState(artifact.content);
  const [draftTitle, setDraftTitle] = useState(artifact.title);
  const [copied, setCopied] = useState(false);
  const updateArtifact = useChatUIStore((s) => s.updateArtifact);

  const exec = useCallback((command: string, value?: string) => {
    document.execCommand(command, false, value);
    editorRef.current?.focus();
  }, []);

  const handleCopy = (e: React.MouseEvent) => {
    e.stopPropagation();
    const text = mode === "rich"
      ? editorRef.current?.innerText || draft
      : draft;
    void copyToClipboard(text, setCopied);
  };

  const syncFromRichEditor = useCallback(() => {
    if (editorRef.current) {
      setDraft(editorRef.current.innerText);
    }
  }, []);

  const switchMode = useCallback((newMode: EditorMode) => {
    if (mode === "rich" && newMode !== "rich") {
      syncFromRichEditor();
    }
    setMode(newMode);
  }, [mode, syncFromRichEditor]);

  const handleRawChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setDraft(e.target.value);
  };

  const handleSave = () => {
    if (mode === "rich" && editorRef.current) {
      updateArtifact(artifact.id, { content: editorRef.current.innerText, title: draftTitle });
    } else {
      updateArtifact(artifact.id, { content: draft, title: draftTitle });
    }
    onBack();
  };

  const handleCancel = () => {
    onBack();
  };

  return (
    <div className="flex flex-col h-full">
      <DetailHeader title={draftTitle} onBack={handleCancel} onTitleChange={setDraftTitle}>
        {mode === "rich" && (
          <>
            <DetailHeaderAction icon={Bold} onClick={(e) => { e.preventDefault(); exec("bold"); }} />
            <DetailHeaderAction icon={Italic} onClick={(e) => { e.preventDefault(); exec("italic"); }} />
            <DetailHeaderAction icon={Code} onClick={(e) => { e.preventDefault(); exec("formatBlock", "pre"); }} />
            <DetailHeaderAction icon={List} onClick={(e) => { e.preventDefault(); exec("insertUnorderedList"); }} />
            <DetailHeaderAction icon={Heading1} onClick={(e) => { e.preventDefault(); exec("formatBlock", "h2"); }} />
            <div className="w-px h-4 bg-border-subtle mx-0.5" />
          </>
        )}
        <DetailHeaderAction icon={Code2} label="Raw" onClick={() => switchMode("raw")} />
        <DetailHeaderAction icon={Type} label="Rich" onClick={() => switchMode("rich")} />
        <DetailHeaderAction icon={Eye} label="Preview" onClick={() => switchMode("preview")} />
        <div className="w-px h-4 bg-border-subtle mx-0.5" />
        <DetailHeaderAction icon={copied ? Check : Copy} onClick={handleCopy} />
        <DetailHeaderAction icon={X} label="Cancel" onClick={handleCancel} />
        <DetailHeaderAction icon={Check} label="Save" onClick={handleSave} variant="accent" />
      </DetailHeader>

      {mode === "raw" ? (
        <textarea
          ref={textareaRef}
          value={draft}
          onChange={handleRawChange}
          className="flex-1 overflow-auto px-5 py-4 text-[12px] leading-relaxed text-foreground font-mono bg-transparent outline-none resize-none"
          spellCheck={false}
        />
      ) : mode === "rich" ? (
        <RichEditor content={draft} editorRef={editorRef} />
      ) : (
        <div className="flex-1 overflow-auto prose prose-sm prose-neutral max-w-none dark:prose-invert text-[12px] leading-relaxed [&_h1]:text-[16px] [&_h2]:text-[14px] [&_h3]:text-[13px] [&_h4]:text-[12px] [&_pre]:text-[11px] [&_code]:text-[11px] px-5 py-4">
          <Markdown content={draft} />
        </div>
      )}
    </div>
  );
}

// Nominal document width an authored HTML report is laid out for. The report is
// a standalone page (its own margins/tables), so in the narrow split panel it
// would overflow and clip. We render the iframe at this fixed width and CSS-
// scale it to fit — the browser-preview idiom — because the sandboxed iframe
// (no allow-same-origin) hides its content size from the parent, so we can't
// measure-and-fit; a sensible nominal width + scale is the robust alternative.
const _ARTIFACT_DOC_WIDTH = 820;
const _ZOOM_MIN = 0.25;
const _ZOOM_MAX = 2;
const _ZOOM_STEP = 0.1;

function ArtifactHtmlFrame({ html, title }: { html: string; title: string }) {
  // null zoom = "fit to width" (auto), a number = user-pinned zoom.
  const [zoom, setZoom] = useState<number | null>(null);
  const [fitScale, setFitScale] = useState(1);

  // Measure the panel via a ref callback (not an effect — effects are banned in
  // component files here). The doc is a fixed _ARTIFACT_DOC_WIDTH wide; scale so
  // it never exceeds the panel and never upscales past 1:1 (which blurs text).
  // A ResizeObserver kept on the node kicks recompute on every panel resize.
  const containerRef = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    const recompute = () => {
      const avail = el.clientWidth;
      setFitScale(avail > 0 ? Math.min(1, avail / _ARTIFACT_DOC_WIDTH) : 1);
    };
    recompute();
    const ro = new ResizeObserver(recompute);
    ro.observe(el);
    // Returned cleanup runs when React detaches the node (ref-callback cleanup).
    return () => ro.disconnect();
  }, []);

  const scale = zoom ?? fitScale;
  const isFit = zoom === null;

  const clamp = (z: number) => Math.min(_ZOOM_MAX, Math.max(_ZOOM_MIN, z));

  return (
    <div ref={containerRef} className="relative w-full h-full overflow-auto bg-secondary/30">
      {/* Zoom controls — float top-right so they never fight the document. */}
      <div className="absolute top-2 right-2 z-10 flex items-center gap-0.5 rounded-md border border-subtle bg-background/90 backdrop-blur px-0.5 py-0.5 shadow-sm">
        <button
          onClick={() => setZoom((z) => clamp((z ?? fitScale) - _ZOOM_STEP))}
          className="p-1 rounded text-content-tertiary hover:text-foreground hover:bg-secondary transition-colors"
          title="Zoom out"
          aria-label="Zoom out"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <span className="text-[10px] tabular-nums text-content-secondary w-8 text-center">
          {Math.round(scale * 100)}%
        </span>
        <button
          onClick={() => setZoom((z) => clamp((z ?? fitScale) + _ZOOM_STEP))}
          className="p-1 rounded text-content-tertiary hover:text-foreground hover:bg-secondary transition-colors"
          title="Zoom in"
          aria-label="Zoom in"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={() => setZoom(null)}
          className={`p-1 rounded transition-colors hover:bg-secondary ${
            isFit ? "text-primary-text" : "text-content-tertiary hover:text-foreground"
          }`}
          title="Fit to width"
          aria-label="Fit to width"
        >
          <Scan className="h-3.5 w-3.5" />
        </button>
      </div>
      {/* The doc renders at its natural width, then scales. The wrapper is sized
          to the SCALED footprint so the scroll area is correct at any zoom. */}
      <div
        style={{
          width: _ARTIFACT_DOC_WIDTH * scale,
          height: `calc(100% / ${scale})`,
          transform: `scale(${scale})`,
          transformOrigin: "top left",
        }}
      >
        <iframe
          srcDoc={withArtifactCsp(html)}
          className="border-0 bg-white"
          style={{ width: _ARTIFACT_DOC_WIDTH, height: "100%" }}
          sandbox="allow-scripts"
          title={title}
        />
      </div>
    </div>
  );
}

function ReferencesPanel({ artifactId }: { artifactId: string }) {
  // The artifact's sources = the datasets its analysis CONSUMED, recorded
  // server-side (never model-supplied). depth:1 lists exactly the artifact's
  // DIRECT input edges — the set the server deterministically recorded as
  // consumed — not the full transitive ancestor closure (which would also pull
  // in those datasets' own upstreams and overstate "sources"). The invocation
  // node between artifact and parents is plumbing the user doesn't need here.
  const [open, setOpen] = useState(false);
  const { data, isLoading } = useDatasetLineage(open ? artifactId : null, {
    direction: "ancestors",
    depth: 1,
  });

  const sources = useMemo(() => {
    if (!data) return [];
    return data.nodes.filter(
      (n) => n.type === "dataset" && n.id !== data.root_id,
    );
  }, [data]);

  return (
    <div className="border-t border-subtle">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1.5 w-full px-3 py-2 text-[10px] font-semibold uppercase tracking-wider text-content-secondary hover:text-foreground transition-colors"
      >
        {open ? (
          <ChevronDown className="h-3 w-3" />
        ) : (
          <ChevronRight className="h-3 w-3" />
        )}
        Sources
        {sources.length > 0 && (
          <span className="text-content-tertiary normal-case font-normal">
            ({sources.length})
          </span>
        )}
      </button>
      {open && (
        <div className="px-3 pb-3">
          {isLoading ? (
            <div className="flex items-center gap-2 py-1 text-[11px] text-content-tertiary">
              <Loader2 className="h-3 w-3 animate-spin" />
              Loading sources…
            </div>
          ) : sources.length === 0 ? (
            <p className="py-1 text-[11px] text-content-tertiary">
              No source datasets recorded — this artifact was authored without
              drawing on a workspace dataset.
            </p>
          ) : (
            <ul className="flex flex-col gap-1">
              {sources.map((s) => (
                <li
                  key={s.id}
                  className="flex items-center gap-2 text-[11px] text-foreground"
                >
                  <Database className="h-3 w-3 shrink-0 text-content-tertiary" />
                  <span className="truncate" title={`${s.label} (${s.id})`}>
                    {s.label}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Offer a binary artifact as a file, since there is nothing to render inline.
 *
 * Reached when the content fetch came back 415 — the artifact is a BLOB, so the
 * only thing the UI can usefully do with it is hand the bytes over.
 */
function ArtifactBinaryDownload({ artifactId }: { artifactId: string }) {
  const client = useFangorn();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleDownload = async () => {
    setError(null);
    setPending(true);
    try {
      // Presigned at click time: the URL expires within minutes, so one minted
      // when this view rendered would likely be dead by the time it was used.
      const { url } = await client.xylem.getDatasetDownloadUrl(artifactId);
      const a = document.createElement("a");
      a.href = url;
      // No `download` attribute — it is ignored cross-origin, and this points
      // at S3. Save-as and the filename come from the signed Content-Disposition.
      a.rel = "noopener";
      a.click();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Download failed");
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="flex flex-col items-center justify-center h-24 gap-2">
      <span className="text-[11px] text-content-tertiary">
        This artifact is binary and cannot be previewed.
      </span>
      <button
        onClick={handleDownload}
        disabled={pending}
        className="flex items-center gap-1.5 text-[10px] px-2 py-0.5 rounded bg-secondary text-foreground hover:bg-secondary/80 disabled:opacity-50 transition-colors"
      >
        <Download className="h-3 w-3" />
        {pending ? "Preparing…" : "Download file"}
      </button>
      {error && <span className="text-[10px] text-destructive-text">{error}</span>}
    </div>
  );
}

/** Where to open a source document: set by whatever sent the reader here. */
interface DocumentFocus {
  citationId?: string;
  page?: number;
  /** Extracted-text table to draw on the document. */
  blocksDatasetId?: string;
  /** Rows of `blocksDatasetId` to draw; all rows when unset. */
  blockRowIds?: string[];
  /** `block_id` values of `blocksDatasetId` to draw (set by the agent). */
  blockIds?: string[];
  /** Keep the explorer's row selection and the boxes in step. */
  syncSelection?: boolean;
  /** Identity of the request that opened this; a new one resets the view. */
  requestId?: string;
}

function ArtifactDetail({
  artifact,
  onBack,
  focus,
}: {
  artifact: Artifact;
  onBack: () => void;
  focus?: DocumentFocus;
}) {
  const client = useFangorn();
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState(false);
  const updateArtifact = useChatUIStore((s) => s.updateArtifact);

  const { loading, loadError, isBinary, handleRetry } = useArtifactContent({
    artifact,
    client,
    updateArtifact,
  });

  // Defense for artifacts persisted before the generator-side fence strip:
  // a stored ```html …``` wrapper must not reach the iframe/markdown view.
  const displayContent = useMemo(
    () => stripEnclosingFence(artifact.content, artifact.type),
    [artifact.content, artifact.type],
  );

  const rewrittenHtml = useMemo(
    () => artifact.type === "html" ? rewriteCdnUrls(displayContent) : undefined,
    [artifact.type, displayContent],
  );
  const inlinedHtml = useInlinedVendorHtml(rewrittenHtml);

  // SVG is an active content format, so it goes through the same sandboxed,
  // CSP'd frame as HTML rather than a second, weaker render path. Wrapping it
  // in a minimal document gives withArtifactCsp a <head> to inject into.
  //
  // Gated on non-empty content, matching inlinedHtml: a persisted artifact is
  // injected with content "" and lazy-loads it, so wrapping unconditionally
  // renders an EMPTY iframe during the load instead of the spinner — a blank
  // map that never resolves into a loading state.
  const svgDoc = useMemo(
    () =>
      artifact.type === "svg" && displayContent.trim()
        ? `<!DOCTYPE html><html><head><style>` +
          `html,body{margin:0;height:100%}svg{display:block;width:100%;height:auto}` +
          `</style></head><body>${displayContent}</body></html>`
        : undefined,
    [artifact.type, displayContent],
  );

  const handleCopy = (e: React.MouseEvent) => {
    e.stopPropagation();
    void copyToClipboard(artifact.content, setCopied);
  };

  // A source document is the original bytes: nothing to edit or copy as text.
  const isDocument = artifact.type === "document";

  const handleTitleChange = (newTitle: string) => {
    updateArtifact(artifact.id, { title: newTitle });
  };

  if (editing) {
    return <ArtifactEditor artifact={artifact} onBack={() => setEditing(false)} />;
  }

  return (
    <div className="flex flex-col h-full">
      <DetailHeader title={artifact.title} onBack={onBack} onTitleChange={handleTitleChange}>
        {!isDocument && (
          <>
            <DetailHeaderAction icon={Pencil} label="Edit" onClick={() => setEditing(true)} />
            <DetailHeaderAction icon={copied ? Check : Copy} onClick={handleCopy} disabled={!artifact.content} />
          </>
        )}
      </DetailHeader>
      <div className="flex-1 overflow-auto">
        {isDocument ? (
          <DocumentArtifactView
            documentId={artifact.id}
            mimeType={artifact.mimeType}
            title={artifact.title}
            citationId={focus?.citationId}
            page={focus?.page}
            blocksDatasetId={focus?.blocksDatasetId}
            blockRowIds={focus?.blockRowIds}
            blockIds={focus?.blockIds}
            syncSelection={focus?.syncSelection}
            requestId={focus?.requestId}
          />
        ) : isBinary ? (
          <ArtifactBinaryDownload artifactId={artifact.id} />
        ) : loadError ? (
          <div className="flex flex-col items-center justify-center h-20 gap-2">
            <span className="text-[11px] text-content-tertiary">Failed to load artifact content</span>
            <button
              onClick={handleRetry}
              className="text-[10px] px-2 py-0.5 rounded bg-secondary text-foreground hover:bg-secondary/80 transition-colors"
            >
              Retry
            </button>
          </div>
        ) : loading ? (
          <div className="flex items-center justify-center h-20">
            <Loader2 className="h-4 w-4 animate-spin text-content-tertiary" />
          </div>
        ) : artifact.type === "html" ? (
          inlinedHtml ? (
            <ArtifactHtmlFrame html={inlinedHtml} title={artifact.title} />
          ) : (
            <div className="flex items-center justify-center h-20">
              <Loader2 className="h-4 w-4 animate-spin text-content-tertiary" />
            </div>
          )
        ) : artifact.type === "svg" ? (
          svgDoc ? (
            <ArtifactHtmlFrame html={svgDoc} title={artifact.title} />
          ) : (
            <div className="flex items-center justify-center h-20">
              <Loader2 className="h-4 w-4 animate-spin text-content-tertiary" />
            </div>
          )
        ) : (
          <div className="prose prose-sm prose-neutral max-w-none dark:prose-invert text-[12px] leading-relaxed [&_h1]:text-[16px] [&_h2]:text-[14px] [&_h3]:text-[13px] [&_h4]:text-[12px] [&_pre]:text-[11px] [&_code]:text-[11px] px-5 py-4">
            <Markdown content={displayContent} />
          </div>
        )}
      </div>
      {/* Provenance: only a persisted artifact has a lineage record to read. */}
      {artifact.persisted && <ReferencesPanel artifactId={artifact.id} />}
    </div>
  );
}

function ArtifactTypeIcon({ type }: { type: string }) {
  if (type === "html") return <Globe className="h-3 w-3 text-info-text" />;
  if (type === "code") return <Code className="h-3 w-3 text-primary-text" />;
  if (type === "svg") return <Image className="h-3 w-3 text-primary-text" />;
  return <FileText className="h-3 w-3 text-content-tertiary" />;
}

export function ArtifactsViewport({ state }: ViewportProps) {
  const allArtifacts = useChatUIStore((s) => s.artifacts);
  const activeArtifactId = useChatUIStore((s) => s.activeArtifactId);
  const setActiveArtifactId = useChatUIStore((s) => s.setActiveArtifactId);
  const addArtifact = useChatUIStore((s) => s.addArtifact);
  // The same resolver the event handlers stamp artifacts with, so the filter
  // below and the tag it filters on can never disagree. An unsent conversation
  // is open but has no id yet, hence null.
  const openChat = useViewportStore(resolveOpenChatId);
  const activeChatId = openChat === UNSENT_CHAT_ID ? null : openChat;

  const objectId = state?.objectId as string | undefined;
  const [viewMode, setViewMode] = useState<"list" | "detail">(
    objectId || activeArtifactId ? "detail" : "list",
  );
  const requestId = state?.requestId as string | undefined;
  useOpenArtifact(objectId, setViewMode, requestId);
  const focus: DocumentFocus = {
    citationId: state?.citationId as string | undefined,
    page: state?.page as number | undefined,
    blocksDatasetId: state?.blocksDatasetId as string | undefined,
    blockRowIds: state?.blockRowIds as string[] | undefined,
    blockIds: state?.blockIds as string[] | undefined,
    syncSelection: state?.syncSelection as boolean | undefined,
    requestId,
  };

  const artifacts = activeChatId
    ? allArtifacts.filter((a) => !a.chatId || a.chatId === activeChatId)
    : allArtifacts;

  const activeArtifact = artifacts.find((a) => a.id === activeArtifactId) ?? artifacts[0];

  const handleNew = () => {
    const id = `artifact-${Date.now()}`;
    addArtifact({
      id,
      title: "Untitled",
      content: "",
      type: "markdown",
      version: 1,
      persisted: false,
      chatId: activeChatId ?? undefined,
    });
    setActiveArtifactId(id);
    setViewMode("detail");
  };

  if (viewMode === "detail" && activeArtifact) {
    return (
      <ArtifactDetail
        artifact={activeArtifact}
        onBack={() => setViewMode("list")}
        focus={focus}
      />
    );
  }

  return (
    <EntityList
      items={artifacts}
      isLoading={false}
      error={null}
      getKey={(a) => a.id}
      getTitle={(a) => a.title}
      getSearchableText={(a) => `${a.title} ${a.type}`}
      onSelect={(a) => {
        setActiveArtifactId(a.id);
        setViewMode("detail");
      }}
      searchPlaceholder="Search artifacts..."
      emptyMessage={
        openChat
          ? "No artifacts yet. Create one or ask the model to generate a report."
          : "Select a chat to view generated artifacts."
      }
      toolbarActions={[
        { label: "New", icon: Plus, onClick: handleNew, variant: "accent" },
      ]}
      renderStatus={(a) => <ArtifactTypeIcon type={a.type} />}
      renderBadges={(a) => (
        <>
          <EntityListBadge label={a.type} variant="default" />
          {a.version > 1 && <EntityListBadge label={`v${a.version}`} variant="accent" />}
        </>
      )}
      renderMeta={(a) => (
        <>
          {a.language && <span>{a.language}</span>}
        </>
      )}
    />
  );
}
