"use client";

import type { BoundingBox } from "@fangorn/core";
import { cn } from "@/lib/utils";

/** One region to outline on a document page. */
export interface DocumentHighlight {
  id: string;
  /** 1-based page the region sits on. */
  page: number;
  /** Page-relative rectangle, 0-1 ratios. */
  bbox: BoundingBox;
  /** Citation number shown on the box. */
  label?: string | number;
  /** Block type of an extracted-text row (LAYOUT_TEXT, TABLE, ...). */
  kind?: string;
  /** Extracted text of the block, shown on hover. */
  text?: string;
}

/**
 * Colour family for a block type, so a page's structure reads at a glance:
 * tables, form fields, headings and body text each get their own hue.
 * Citations (no kind) use the accent.
 */
export function kindTone(kind: string | undefined): "table" | "form" | "heading" | "line" | "text" | "accent" {
  if (!kind) return "accent";
  if (kind === "TABLE" || kind === "CELL" || kind === "LAYOUT_TABLE") return "table";
  if (kind === "KEY_VALUE_SET" || kind === "SELECTION_ELEMENT") return "form";
  if (kind === "LAYOUT_TITLE" || kind === "LAYOUT_SECTION_HEADER") return "heading";
  if (kind === "LINE" || kind === "WORD") return "line";
  return "text";
}

const TONE_CLASSES = {
  accent: { idle: "border-accent/60 bg-accent/10 hover:bg-accent/20", active: "border-accent bg-accent/25" },
  table: { idle: "border-info/70 bg-info/10 hover:bg-info/20", active: "border-info bg-info/30" },
  form: { idle: "border-success/70 bg-success/10 hover:bg-success/20", active: "border-success bg-success/30" },
  heading: { idle: "border-warning/70 bg-warning/10 hover:bg-warning/20", active: "border-warning bg-warning/30" },
  text: { idle: "border-primary/60 bg-primary/10 hover:bg-primary/20", active: "border-primary bg-primary/30" },
  line: { idle: "border-content-tertiary/50 bg-content-tertiary/5 hover:bg-content-tertiary/15", active: "border-content-tertiary bg-content-tertiary/25" },
} as const;

interface BboxOverlayProps {
  highlights: DocumentHighlight[];
  activeId?: string | null;
  onSelect?: (id: string) => void;
}

/**
 * Scroll the focused box into view when it mounts. A ref callback, not an
 * effect: the box remounts whenever the page changes, which is exactly when
 * the reader needs to be taken to it.
 */
function scrollIntoViewOnMount(el: HTMLDivElement | null) {
  el?.scrollIntoView?.({ block: "center", inline: "center" });
}

/**
 * Draw highlight rectangles over a page.
 *
 * Must be rendered inside an element that is exactly the size of the page
 * (`position: relative`). Textract boxes are 0-1 page ratios, so percentages
 * place them correctly at any zoom with no transform.
 */
export function BboxOverlay({ highlights, activeId, onSelect }: BboxOverlayProps) {
  return (
    <div className="absolute inset-0 pointer-events-none" data-testid="bbox-overlay">
      {highlights.map((h) => {
        const isActive = h.id === activeId;
        return (
          <div
            key={h.id}
            ref={isActive ? scrollIntoViewOnMount : undefined}
            data-testid={`bbox-${h.id}`}
            data-active={isActive}
            onClick={onSelect ? () => onSelect(h.id) : undefined}
            title={h.text ? `${h.kind ?? "Block"}: ${h.text}` : h.kind}
            className={cn(
              "absolute rounded-[2px] border-2 pointer-events-auto",
              TONE_CLASSES[kindTone(h.kind)][isActive ? "active" : "idle"],
            )}
            style={{
              left: `${h.bbox.left * 100}%`,
              top: `${h.bbox.top * 100}%`,
              width: `${h.bbox.width * 100}%`,
              height: `${h.bbox.height * 100}%`,
            }}
          >
            {h.label !== undefined && (
              <span className="absolute -top-2 -right-2 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[9px] font-medium text-accent-foreground">
                {h.label}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}
