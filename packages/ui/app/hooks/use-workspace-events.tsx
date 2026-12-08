"use client";

import { useEffect, useRef } from "react";
import { useFangorn } from "@fangorn/react";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { getEventHandler } from "@/lib/store/message/event-handler-registry";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { persistToLocalStorage } from "@/lib/utils/storage";
import { STREAM_IDLE_TIMEOUT_MS } from "@/lib/store/message/sse-abort";

const READ_NOTIFS_KEY = "fangorn:read-notifications";

function getReadNotifIds(): Set<string> {
  try {
    const raw = localStorage.getItem(READ_NOTIFS_KEY);
    return raw ? new Set(JSON.parse(raw)) : new Set();
  } catch {
    return new Set();
  }
}

/**
 * Persist a general (message-store) notification's read state to localStorage,
 * capped at the most recent 200 ids. Alert-feed dismissals do NOT go here —
 * those are server-tracked per-user acknowledgements — this is only for the
 * ambient chat/scheduled notifications the message store holds client-side.
 */
export function markNotifReadPersist(id: string) {
  const ids = getReadNotifIds();
  ids.add(id);
  // Guarded: a quota or private-mode error must not escape the bell's click
  // handler.
  persistToLocalStorage(READ_NOTIFS_KEY, [...ids].slice(-200));
}

/**
 * Subscribes to the workspace-level SSE stream for ambient background-run
 * notifications (scheduled execution lifecycle) and routes each frame through
 * the shared event-handler registry — the same dispatch the chat stream uses.
 *
 * Alerts are NOT streamed here: a monitor's state is a server-owned xylem row
 * and the notification feed is a derived view over it (GET /alerts/feed), which
 * the notification bell polls directly. There is no per-firing alert event.
 */
export function useWorkspaceEvents(workspaceId: string | undefined) {
  const client = useFangorn();
  const activeWorkspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    // Connect only once the active-workspace store matches the route: the SDK
    // derives both the workspace-scoped session token and the workspace header
    // from it, so an earlier connect authenticates against the user's default
    // workspace and entmoot rejects the stream (403) for a workspace mismatch.
    if (!workspaceId || activeWorkspaceId !== workspaceId) return;

    const controller = new AbortController();
    abortRef.current = controller;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    async function connect() {
      try {
        const stream = client.entmoot.streamWorkspaceEvents(
          workspaceId!,
          controller.signal,
          {
            types: "scheduled_execution_completed",
            // The server heartbeats every 15s: silence past the watchdog means
            // a dead connection, which ends the read so we reconnect below.
            idleTimeoutMs: STREAM_IDLE_TIMEOUT_MS,
          },
        );

        for await (const frame of stream) {
          if (!frame.data) continue;
          const event = frame.data;
          const handler = getEventHandler(event.type);
          if (!handler) continue;
          // The workspace stream only needs each event's store side-effects
          // (e.g. a failed scheduled run appends a notification), so drive the
          // handler against the message store directly.
          try {
            handler(
              useMessageStore.getState,
              useMessageStore.setState,
              event,
            );
          } catch (err) {
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.warn(`[workspace-events] handler for ${event.type} threw`, err);
          }
        }
      } catch (err: unknown) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        console.warn("[workspace-events] stream disconnected, reconnecting...");
      }

      if (!controller.signal.aborted) {
        reconnectTimer = setTimeout(() => {
          if (!controller.signal.aborted) connect();
        }, 3000);
      }
    }

    connect();

    return () => {
      controller.abort();
      abortRef.current = null;
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, [workspaceId, activeWorkspaceId, client]);
}
