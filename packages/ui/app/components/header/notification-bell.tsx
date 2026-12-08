"use client";

import { useState, useCallback, useRef, useMemo } from "react";
import { Bell, X, Check, AlertTriangle, AlertCircle } from "lucide-react";
import { formatDistanceToNow } from "date-fns";
import { cn } from "@/lib/utils";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import { markNotifReadPersist } from "@/hooks/use-workspace-events";
import { useClickOutside } from "@/hooks/use-click-outside";
import { useEventListener } from "@/hooks/use-event-listener";
import {
  useAlertFeed,
  useAcknowledgeAlert,
} from "@/components/viewports/alerts/use-alerts";

// The bell shows two kinds of unread item, unified into one list:
//  - Alert-feed entries: server-derived (GET /alerts/feed), dismissed by an
//    acknowledge call (per-user, server-owned). No client read-state.
//  - Ambient message notifications: chat/scheduled-run notices held in the
//    message store, dismissed client-side with localStorage persistence.
// The frontend stays dumb about alert state — it never decides what is unread,
// it just renders the feed the server returns.

interface BellItem {
  key: string;
  kind: "alert" | "message";
  message: string;
  timestamp: string | null;
  onClick: () => void;
}

export function NotificationBell() {
  const [isOpen, setIsOpen] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  // --- Alert feed (server-derived) ---
  const { data: feed } = useAlertFeed();
  const acknowledge = useAcknowledgeAlert();
  const setViewportStateByType = useViewportStore(
    (s) => s.setViewportStateByType,
  );

  const openAlert = useCallback(
    (alertId: string) => {
      // Dismiss from the feed (per-user ack), then deep-link the alerts
      // viewport straight to this monitor's "why?" view.
      acknowledge.mutate(alertId);
      handleUIAction({
        action: "ensure_viewport",
        params: { viewport_type: "alerts" },
      });
      setViewportStateByType("alerts", { viewMode: "detail", alertId });
    },
    [acknowledge, setViewportStateByType],
  );

  // --- Ambient message notifications (client-side) ---
  const notifications = useMessageStore((s) => s.notifications);
  const _markRead = useMessageStore((s) => s.markNotificationRead);
  const _markAllRead = useMessageStore((s) => s.markAllNotificationsRead);

  const markMessageRead = useCallback(
    (id: string) => {
      _markRead(id);
      markNotifReadPersist(id);
    },
    [_markRead],
  );

  const unreadMessages = useMemo(
    () => (notifications || []).filter((n) => !n.read),
    [notifications],
  );

  // --- Unified, newest-first item list ---
  const items = useMemo<BellItem[]>(() => {
    const alertItems: BellItem[] = (feed || []).map((a) => ({
      key: `alert-${a.id}`,
      kind: "alert",
      message: a.reason ? `${a.name}: ${a.reason}` : a.name,
      timestamp: a.state_changed_at,
      onClick: () => {
        setIsOpen(false);
        openAlert(a.id);
      },
    }));
    const messageItems: BellItem[] = unreadMessages.map((n) => ({
      key: `msg-${n.id}`,
      kind: "message",
      message: n.message,
      timestamp: n.timestamp ?? null,
      onClick: () => {
        markMessageRead(n.id);
        setIsOpen(false);
      },
    }));
    return [...alertItems, ...messageItems].sort((a, b) => {
      const ta = a.timestamp ? new Date(a.timestamp).getTime() : 0;
      const tb = b.timestamp ? new Date(b.timestamp).getTime() : 0;
      return tb - ta;
    });
  }, [feed, unreadMessages, openAlert, markMessageRead]);

  const totalUnread = items.length;

  const markAll = useCallback(() => {
    (feed || []).forEach((a) => acknowledge.mutate(a.id));
    _markAllRead();
    (notifications || []).forEach((n) => markNotifReadPersist(n.id));
  }, [feed, acknowledge, _markAllRead, notifications]);

  const toggle = useCallback(() => setIsOpen((prev) => !prev), []);
  const closePanel = useCallback(() => setIsOpen(false), []);
  useClickOutside(isOpen, closePanel, panelRef, buttonRef);

  // Keyboard closes (Escape, the X button) hand focus back to the bell, so it
  // isn't dropped on <body> when the panel unmounts. Click-away does not: the
  // user has already moved on to whatever they clicked.
  const closePanelAndReturnFocus = useCallback(() => {
    setIsOpen(false);
    buttonRef.current?.focus();
  }, []);

  useEventListener(
    isOpen && typeof document !== "undefined" ? document : null,
    "keydown",
    (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // Escape is consumed by the open panel: the workspace-wide Escape
      // shortcut (close floating pane / clear selection) must not also fire.
      e.stopPropagation();
      closePanelAndReturnFocus();
    },
  );

  return (
    <div className="relative">
      <button
        ref={buttonRef}
        onClick={toggle}
        className={cn(
          "p-1 rounded transition-colors relative",
          // The header is dark in both themes: use fixed light colours, like the
          // Home link, not theme text tokens (which go dark in light mode).
          isOpen ? "text-white" : "text-white/50 hover:text-white/90",
        )}
        title="Notifications"
      >
        <Bell className="h-4 w-4" />
        {totalUnread > 0 && (
          <span className="absolute -top-1 -right-1 h-4 min-w-4 px-1 rounded-full bg-destructive text-[10px] leading-none text-destructive-foreground flex items-center justify-center font-semibold">
            {totalUnread > 9 ? "9+" : totalUnread}
          </span>
        )}
      </button>

      {isOpen && (
        <div
          ref={panelRef}
          className="absolute right-0 top-8 w-80 bg-surface-elevated rounded-md shadow-lg border border-chrome-border z-50 overflow-hidden"
        >
          <div className="px-4 py-2.5 border-b border-chrome-border flex items-center justify-between">
            <span className="text-sm font-semibold text-foreground">
              Notifications
            </span>
            <div className="flex items-center gap-3">
              {totalUnread > 0 && (
                <button
                  onClick={markAll}
                  className="text-xs text-primary-text hover:underline"
                >
                  Clear all
                </button>
              )}
              <button
                onClick={closePanelAndReturnFocus}
                aria-label="Close notifications"
                className="text-content-muted hover:text-content-secondary"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <div className="max-h-80 overflow-y-auto p-2">
            {items.length === 0 ? (
              <div className="py-8 text-center text-xs text-content-tertiary">
                No new notifications
              </div>
            ) : (
              items.map((item) => {
                const timeAgo = item.timestamp
                  ? formatDistanceToNow(new Date(item.timestamp), {
                      addSuffix: true,
                    })
                  : "";
                const Icon =
                  item.kind === "alert" ? AlertTriangle : AlertCircle;
                return (
                  <div
                    key={item.key}
                    onClick={item.onClick}
                    className={cn(
                      "p-2.5 mb-1.5 rounded-md border transition-colors text-xs cursor-pointer",
                      item.kind === "alert"
                        ? "border-red-400/40 bg-red-400/5 hover:bg-red-400/10"
                        : "border-primary/40 bg-primary/5 hover:bg-surface-secondary",
                    )}
                  >
                    <div className="flex items-start gap-2.5">
                      <Icon
                        className={cn(
                          "h-4 w-4 mt-0.5 shrink-0",
                          item.kind === "alert"
                            ? "text-red-500"
                            : "text-warning-text",
                        )}
                      />
                      <div className="flex-1 min-w-0">
                        <div className="font-medium text-foreground leading-snug">
                          {item.message}
                        </div>
                        {timeAgo && (
                          <div className="text-[11px] text-content-tertiary mt-1">
                            {timeAgo}
                          </div>
                        )}
                      </div>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          item.onClick();
                        }}
                        className="text-content-muted hover:text-content-secondary shrink-0"
                        title="Dismiss"
                      >
                        <Check className="h-4 w-4" />
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
