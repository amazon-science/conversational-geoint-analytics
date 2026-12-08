"use client";

import { useState, useEffect } from "react";
import { useRuntimeConfig } from "@/components/providers/runtime-config-provider";

/** Tile host named by the style JSON bundled in the UI image. */
const CDN_TILE_HOST = "tiles.basemaps.cartocdn.com";

/** The style JSONs shipped in the UI image, which name {@link CDN_TILE_HOST}. */
const BUNDLED_STYLES = [
  "/map-styles/positron-fangorn.json",
  "/map-styles/dark-matter-fangorn.json",
];
const CDN_TILE_URL_RE = new RegExp(
  `https?://${CDN_TILE_HOST.replace(/\./g, "\\.")}`,
  "g",
);

// A blank basemap is indistinguishable from a working one over empty ocean, so
// each cause is warned once per page load — enough to diagnose, not to spam.
const reported = new Set<string>();

function reportOnce(reason: string, message: string): void {
  if (reported.has(reason)) return;
  reported.add(reason);
  console.warn(`[basemap] ${message}`);
}

export function useRewrittenMapStyle(styleUrl: string): object | string {
  const TILE_BASE_URL = useRuntimeConfig().tileBaseUrl || "";
  const [rewrittenStyle, setRewrittenStyle] = useState<object | null>(null);

  const bundledStyle = BUNDLED_STYLES.includes(styleUrl);

  useEffect(() => {
    if (!TILE_BASE_URL) {
      if (bundledStyle) {
        reportOnce(
          "cdn-tiles",
          `serving the bundled style ${styleUrl}, whose tiles, sprites and ` +
            `glyphs load from ${CDN_TILE_HOST} — a deployment without internet ` +
            `egress will draw an empty map. Point NEXT_PUBLIC_TILE_BASE_URL at ` +
            `a self-hosted tile server (Helm: ui.env.NEXT_PUBLIC_TILE_BASE_URL), ` +
            `or replace the style via NEXT_PUBLIC_BASEMAP_STYLE.`,
        );
      }
      return;
    }
    let cancelled = false;
    fetch(styleUrl)
      .then((r) => r.json())
      .then((style) => {
        if (cancelled) return;
        const base = TILE_BASE_URL.replace(/\/$/, "");
        const rewrite = (url: string) => url.replace(CDN_TILE_URL_RE, base);
        if (style.sources) {
          for (const src of Object.values(style.sources) as Record<string, unknown>[]) {
            if (typeof src.url === "string") src.url = rewrite(src.url);
            if (Array.isArray(src.tiles)) src.tiles = src.tiles.map(rewrite);
          }
        }
        if (typeof style.sprite === "string") style.sprite = rewrite(style.sprite);
        if (typeof style.glyphs === "string") style.glyphs = rewrite(style.glyphs);
        setRewrittenStyle(style);
      })
      .catch(() => {
        if (cancelled) return;
        setRewrittenStyle(null);
        reportOnce(
          "rewrite-failed",
          `could not read ${styleUrl} to redirect its tiles at ${TILE_BASE_URL}; ` +
            `the map will be blank — the style still names ${CDN_TILE_HOST}, which ` +
            `the derived tile-base CSP no longer allows. Mirror the style locally ` +
            `via NEXT_PUBLIC_BASEMAP_STYLE, or add ${CDN_TILE_HOST} to ` +
            `BASEMAP_TILE_ORIGIN.`,
        );
      });
    return () => { cancelled = true; };
  }, [styleUrl, TILE_BASE_URL, bundledStyle]);

  if (!TILE_BASE_URL) return styleUrl;
  return rewrittenStyle || styleUrl;
}
