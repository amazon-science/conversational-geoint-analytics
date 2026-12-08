"use client";

import { useEffect, useMemo, useState } from "react";

const VENDOR_SCRIPT_RE = /<script\s+src="(\/vendor\/[^"]+)"[^>]*><\/script>/gi;

export function useInlinedVendorHtml(html: string | undefined): string | null {
  const [inlined, setInlined] = useState<string | null>(null);
  const key = useMemo(() => html ?? "", [html]);

  useEffect(() => {
    if (!key) return;

    let cancelled = false;

    async function inlineScripts() {
      const matches = [...key.matchAll(VENDOR_SCRIPT_RE)];
      if (matches.length === 0) {
        if (!cancelled) setInlined(key);
        return;
      }

      const fetched = await Promise.all(
        matches.map(async (m) => {
          try {
            const res = await fetch(m[1]);
            if (!res.ok) return { tag: m[0], content: "" };
            return { tag: m[0], content: await res.text() };
          } catch {
            return { tag: m[0], content: "" };
          }
        }),
      );

      let result = key;
      for (const { tag, content } of fetched) {
        result = result.replace(tag, `<script>${content}</script>`);
      }

      if (!cancelled) setInlined(result);
    }

    inlineScripts();
    return () => { cancelled = true; };
  }, [key]);

  return key ? inlined : null;
}
