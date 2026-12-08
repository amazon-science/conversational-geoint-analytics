"use client";

import { useContext, useRef } from "react";
import { FangornContext } from "@fangorn/react";
import { PluginRegistryContext, type Operator } from "@fangorn/plugins";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useViewportStore } from "@/lib/store";
import { toggleCommandPalette } from "@/components/command-palette/command-palette";
import { useEventListener } from "@/hooks/use-event-listener";
import {
  boundShortcut,
  directParams,
  isPaletteListed,
} from "@/lib/plugins/palette-commands";
import { buildOperatorContext } from "@/lib/plugins/operator-context";

/**
 * Whether `e` is the operator shortcut `shortcut` ("mod+alt+n", "escape").
 * "mod" is Cmd or Ctrl; modifiers must match exactly. Letter keys also
 * match by physical key, since Alt/Option rewrites `e.key` on macOS.
 */
export function matchesShortcut(e: KeyboardEvent, shortcut: string): boolean {
  const parts = shortcut.toLowerCase().split("+").map((p) => p.trim());
  const key = parts[parts.length - 1];
  const mods = new Set(parts.slice(0, -1));
  if (mods.has("mod") !== (e.metaKey || e.ctrlKey)) return false;
  if (mods.has("shift") !== e.shiftKey) return false;
  if (mods.has("alt") !== e.altKey) return false;
  if (e.key.toLowerCase() === key) return true;
  return /^[a-z]$/.test(key) && e.code === `Key${key.toUpperCase()}`;
}

/**
 * Global keyboard shortcuts for the workspace.
 * Register this hook at the workspace layout level.
 *
 * Besides the fixed bindings below, every registered operator's `shortcut`
 * is bound here, so a shortcut the palette shows is one that works.
 * Escape's fixed binding is "Clear Selection"'s shortcut.
 */
export function useKeyboardShortcuts() {
  const lastKeyTimes = useRef<Record<string, number>>({});
  const registry = useContext(PluginRegistryContext);
  const client = useContext(FangornContext);

  useEventListener(
    typeof window !== "undefined" ? window : null,
    "keydown",
    (e: KeyboardEvent) => {
      const meta = e.metaKey || e.ctrlKey;
      const shift = e.shiftKey;

      const shortcutKey = `${meta ? "meta+" : ""}${shift ? "shift+" : ""}${e.altKey ? "alt+" : ""}${e.key}`;
      if (Date.now() - (lastKeyTimes.current[shortcutKey] ?? 0) < 100) {
        return;
      }
      lastKeyTimes.current[shortcutKey] = Date.now();

      const target = e.target as HTMLElement;
      const isInput =
        target.tagName === "INPUT" ||
        target.tagName === "TEXTAREA" ||
        target.isContentEditable;

      if (meta && e.key === "k") {
        e.preventDefault();
        toggleCommandPalette();
        return;
      }

      if (meta && e.key === "\\") {
        e.preventDefault();
        const vs = useViewportStore.getState();
        if (vs.floatingViewport) {
          vs.closeFloatingViewport();
        } else {
          vs.popOutViewport("chat");
        }
        return;
      }

      if (meta && shift && e.key === "D") {
        e.preventDefault();
        const html = document.documentElement;
        html.classList.toggle("dark");
        return;
      }

      if (e.key === "Escape" && !isInput) {
        const vs = useViewportStore.getState();
        if (vs.floatingViewport) {
          vs.closeFloatingViewport();
        } else {
          useSelectionStore.getState().clearSelection();
        }
        return;
      }

      // Operator shortcuts. Unmodified keys stay with text fields, and so
      // does AltGr: Windows reports it as Ctrl+Alt, so without this guard
      // typing a character such as Polish AltGr+N ("ń") would run the
      // command bound to mod+alt+n.
      if (!registry || !client || (isInput && !meta && !e.altKey)) return;
      if (e.getModifierState?.("AltGraph")) return;
      const ctx = buildOperatorContext(client);
      const op: Operator | undefined = registry.operators
        .list()
        .find((o) => {
          const shortcut = boundShortcut(o);
          return (
            !!shortcut && matchesShortcut(e, shortcut) && isPaletteListed(o, ctx)
          );
        });
      if (!op) return;
      e.preventDefault();
      // ops.invoke, like a plugin: the provider builds the context and
      // notifies operatorExecuted listeners.
      void registry.ops
        .invoke(op.id, directParams(op, ctx))
        .then((result) => {
          if (result.status === "error") {
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Operator ${op.id} failed:`, result.message);
          }
        });
    },
  );
}
