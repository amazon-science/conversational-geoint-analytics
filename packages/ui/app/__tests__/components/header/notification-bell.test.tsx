/**
 * Contract of NotificationBell (components/header/notification-bell.tsx):
 *
 * The bell unifies TWO kinds of unread item into one newest-first list:
 *  - Alert-feed entries: server-derived (useAlertFeed), dismissed by an
 *    acknowledge call (per-user, server-owned). No client read-state.
 *  - Ambient message notifications: chat/scheduled-run notices held in the
 *    message store, dismissed client-side with localStorage persistence.
 *
 * - The bell button (title "Notifications") shows a badge with the merged
 *   unread count (feed entries + unread message notifications), capped at "9+"
 *   above 9. No badge when the merged count is zero.
 * - The dropdown is closed by default; the bell toggles it and the X closes it.
 * - Escape closes the open panel without reaching the workspace-wide Escape
 *   shortcut. Escape and the X both return focus to the bell.
 * - Each item shows its message and a relative "ago" time. An alert-feed item's
 *   message is "<name>: <reason>" (or just the name).
 * - Clicking an alert-feed item: closes the panel, acknowledges it
 *   (acknowledge.mutate(id)), fires handleUIAction ensure_viewport("alerts"),
 *   and deep-links the alerts viewport via
 *   setViewportStateByType("alerts", { viewMode: "detail", alertId }).
 * - Clicking a message item marks it read (store dispatch + localStorage
 *   persistence) and closes the panel, WITHOUT any viewport action.
 * - "Clear all" (shown only when something is unread) acknowledges every feed
 *   entry, marks all messages read, and persists every message id.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import { NotificationBell } from "@/components/header/notification-bell";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import {
  useAlertFeed,
  useAcknowledgeAlert,
} from "@/components/viewports/alerts/use-alerts";
import type { Notification } from "@/lib/store/message/message-types";

// --- Boundary mocks ---

// zustand message store (components are tested against a mocked store).
jest.mock("@/lib/store/message/message-slice", () => ({
  useMessageStore: jest.fn(),
}));

// viewport store — only setViewportStateByType is consumed by the bell.
jest.mock("@/lib/store/viewport-slice", () => ({
  useViewportStore: jest.fn(),
}));

// Store-action dispatcher for viewport manipulation (store boundary).
jest.mock("@/lib/store/ui-action-handler", () => ({
  handleUIAction: jest.fn(),
}));

// Alert data hooks (network boundary).
jest.mock("@/components/viewports/alerts/use-alerts", () => ({
  useAlertFeed: jest.fn(),
  useAcknowledgeAlert: jest.fn(),
}));

// Network/SSE client pulled in transitively via @/hooks/use-workspace-events.
// The real markNotifReadPersist (localStorage) is kept — we assert on it.
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({}),
}));

// The shared __mocks__/lucide-react.js is missing some icons — extend it.
jest.mock("lucide-react", () => {
  const ReactLib = require("react");
  const shared = jest.requireActual("@/__mocks__/lucide-react.js");
  const makeIcon = (name: string) => {
    const MockIcon = ReactLib.forwardRef((props: object, ref: unknown) =>
      ReactLib.createElement("svg", {
        ref,
        "data-testid": `lucide-${name.toLowerCase()}`,
        "aria-label": name,
        ...props,
      }),
    );
    MockIcon.displayName = `Lucide${name}`;
    return MockIcon;
  };
  return new Proxy(shared, {
    get: (target, prop) =>
      prop in target ? target[prop as string] : makeIcon(String(prop)),
  });
});

const READ_NOTIFS_KEY = "fangorn:read-notifications";

const mockMarkRead = jest.fn();
const mockMarkAllRead = jest.fn();
const mockAcknowledgeMutate = jest.fn();
const mockSetViewportStateByType = jest.fn();

function makeNotification(overrides: Partial<Notification> = {}): Notification {
  return {
    id: "n-1",
    eventType: "status",
    message: "Something happened",
    timestamp: new Date(Date.now() - 5 * 60 * 1000).toISOString(), // 5 min ago
    read: false,
    ...overrides,
  };
}

// AlertSummary-shaped feed entry.
function makeFeedAlert(overrides: Record<string, unknown> & { id: string }) {
  return {
    workspace_id: "ws-1",
    name: "Dark ships",
    description: "",
    script_id: "script-1",
    state: "alarm",
    reason: "3 vessels went dark",
    state_changed_at: new Date(Date.now() - 2 * 60 * 1000).toISOString(),
    last_run_at: null,
    ...overrides,
  };
}

function setStoreNotifications(notifications: Notification[] | undefined) {
  const state = {
    notifications,
    markNotificationRead: mockMarkRead,
    markAllNotificationsRead: mockMarkAllRead,
  };
  (useMessageStore as unknown as jest.Mock).mockImplementation(
    (selector: (s: typeof state) => unknown) => selector(state),
  );
}

function setFeed(feed: ReturnType<typeof makeFeedAlert>[]) {
  (useAlertFeed as jest.Mock).mockReturnValue({ data: feed });
}

function persistedIds(): string[] {
  const raw = localStorage.getItem(READ_NOTIFS_KEY);
  return raw ? JSON.parse(raw) : [];
}

async function openPanel(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByTitle("Notifications"));
  expect(screen.getByText("Notifications")).toBeInTheDocument();
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  setStoreNotifications([]);
  setFeed([]);
  (useAcknowledgeAlert as jest.Mock).mockReturnValue({
    mutate: mockAcknowledgeMutate,
  });
  (useViewportStore as unknown as jest.Mock).mockImplementation(
    (selector: (s: { setViewportStateByType: typeof mockSetViewportStateByType }) => unknown) =>
      selector({ setViewportStateByType: mockSetViewportStateByType }),
  );
});

describe("NotificationBell — badge", () => {
  it("shows no badge when there is nothing unread", () => {
    render(<NotificationBell />);
    const button = screen.getByTitle("Notifications");
    expect(button.querySelector("span")).toBeNull();
  });

  it("tolerates an undefined notifications array (no badge, empty panel)", async () => {
    setStoreNotifications(undefined);
    const user = userEvent.setup();
    render(<NotificationBell />);
    expect(screen.getByTitle("Notifications").querySelector("span")).toBeNull();
    await openPanel(user);
    expect(screen.getByText("No new notifications")).toBeInTheDocument();
  });

  it("counts only unread message notifications in the badge", () => {
    setStoreNotifications([
      makeNotification({ id: "a", read: false }),
      makeNotification({ id: "b", read: true }),
      makeNotification({ id: "c", read: false }),
    ]);
    render(<NotificationBell />);
    expect(screen.getByText("2")).toBeInTheDocument();
  });

  it("merges the alert feed and unread messages into the badge count", () => {
    setFeed([makeFeedAlert({ id: "al-1" }), makeFeedAlert({ id: "al-2" })]);
    setStoreNotifications([makeNotification({ id: "a", read: false })]);
    render(<NotificationBell />);
    expect(screen.getByText("3")).toBeInTheDocument();
  });

  it("caps the badge at 9+ when the merged count exceeds 9", () => {
    setStoreNotifications(
      Array.from({ length: 10 }, (_, i) =>
        makeNotification({ id: `n-${i}`, message: `msg ${i}` }),
      ),
    );
    render(<NotificationBell />);
    expect(screen.getByText("9+")).toBeInTheDocument();
  });

  it("shows the exact count at the 9 boundary", () => {
    setStoreNotifications(
      Array.from({ length: 9 }, (_, i) =>
        makeNotification({ id: `n-${i}`, message: `msg ${i}` }),
      ),
    );
    render(<NotificationBell />);
    expect(screen.getByText("9")).toBeInTheDocument();
    expect(screen.queryByText("9+")).not.toBeInTheDocument();
  });
});

describe("NotificationBell — panel open/close", () => {
  it("is closed by default and toggles open/closed via the bell", async () => {
    const user = userEvent.setup();
    render(<NotificationBell />);
    expect(screen.queryByText("Notifications")).not.toBeInTheDocument();

    await user.click(screen.getByTitle("Notifications"));
    expect(screen.getByText("Notifications")).toBeInTheDocument();
    expect(screen.getByText("No new notifications")).toBeInTheDocument();

    await user.click(screen.getByTitle("Notifications"));
    expect(screen.queryByText("Notifications")).not.toBeInTheDocument();
  });

  it("closes via the X button", async () => {
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);
    const closeButton = screen
      .getByTestId("lucide-x")
      .closest("button") as HTMLButtonElement;
    await user.click(closeButton);
    expect(screen.queryByText("Notifications")).not.toBeInTheDocument();
  });
});

describe("NotificationBell — list rendering", () => {
  it("lists unread messages and alert-feed entries with a relative time", async () => {
    setFeed([makeFeedAlert({ id: "al-1", name: "Dark ships", reason: "AIS gap" })]);
    setStoreNotifications([
      makeNotification({ id: "u1", message: "Unread thing" }),
      makeNotification({ id: "r1", message: "Read thing", read: true }),
    ]);
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);

    expect(screen.getByText("Unread thing")).toBeInTheDocument();
    expect(screen.queryByText("Read thing")).not.toBeInTheDocument();
    // Alert-feed message is "<name>: <reason>".
    expect(screen.getByText("Dark ships: AIS gap")).toBeInTheDocument();
    expect(screen.getByText(/5 minutes ago/)).toBeInTheDocument();
    expect(screen.queryByText("No new notifications")).not.toBeInTheDocument();
  });
});

describe("NotificationBell — item click", () => {
  it("alert-feed item click acknowledges, closes the panel, and deep-links the alert", async () => {
    setFeed([makeFeedAlert({ id: "al-42", name: "Vessel loitering", reason: "6h idle" })]);
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);

    await user.click(screen.getByText("Vessel loitering: 6h idle"));

    // Acknowledged (per-user dismiss).
    expect(mockAcknowledgeMutate).toHaveBeenCalledWith("al-42");
    // Panel closed.
    expect(screen.queryByText("Notifications")).not.toBeInTheDocument();
    // Ensured + deep-linked the alerts viewport to this monitor.
    expect(handleUIAction).toHaveBeenCalledWith({
      action: "ensure_viewport",
      params: { viewport_type: "alerts" },
    });
    expect(mockSetViewportStateByType).toHaveBeenCalledWith("alerts", {
      viewMode: "detail",
      alertId: "al-42",
    });
  });

  it("message item click marks it read and closes the panel without viewport actions", async () => {
    setStoreNotifications([
      makeNotification({ id: "doc-1", message: "Document ready" }),
    ]);
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);

    await user.click(screen.getByText("Document ready"));

    expect(mockMarkRead).toHaveBeenCalledWith("doc-1");
    expect(persistedIds()).toEqual(["doc-1"]);
    expect(screen.queryByText("Notifications")).not.toBeInTheDocument();
    // A message item never touches the alerts viewport.
    expect(handleUIAction).not.toHaveBeenCalled();
    expect(mockSetViewportStateByType).not.toHaveBeenCalled();
    expect(mockAcknowledgeMutate).not.toHaveBeenCalled();
  });
});

describe("NotificationBell — clear all", () => {
  it("acknowledges the feed, marks all messages read, and persists message ids", async () => {
    setFeed([makeFeedAlert({ id: "al-1" }), makeFeedAlert({ id: "al-2" })]);
    setStoreNotifications([
      makeNotification({ id: "a", read: false }),
      makeNotification({ id: "b", read: true }),
    ]);
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);

    await user.click(screen.getByText("Clear all"));

    // Every feed entry acknowledged.
    expect(mockAcknowledgeMutate).toHaveBeenCalledWith("al-1");
    expect(mockAcknowledgeMutate).toHaveBeenCalledWith("al-2");
    // All messages marked read and every id persisted (read or not).
    expect(mockMarkAllRead).toHaveBeenCalledTimes(1);
    expect(persistedIds().sort()).toEqual(["a", "b"]);
  });

  it("hides 'Clear all' when nothing is unread", async () => {
    setStoreNotifications([makeNotification({ id: "a", read: true })]);
    const user = userEvent.setup();
    render(<NotificationBell />);
    await openPanel(user);
    expect(screen.queryByText("Clear all")).not.toBeInTheDocument();
  });
});

describe("NotificationBell — keyboard close and focus return", () => {
  it("closes on Escape and returns focus to the bell", async () => {
    const user = userEvent.setup();
    render(<NotificationBell />);
    const bell = screen.getByTitle("Notifications");

    bell.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByLabelText("Close notifications")).toBeInTheDocument();

    await user.keyboard("{Escape}");

    expect(screen.queryByLabelText("Close notifications")).toBeNull();
    expect(document.activeElement).toBe(bell);
  });

  it("returns focus to the bell on Escape from inside the panel", async () => {
    const user = userEvent.setup();
    render(<NotificationBell />);
    const bell = screen.getByTitle("Notifications");

    await openPanel(user);
    screen.getByLabelText("Close notifications").focus();
    await user.keyboard("{Escape}");

    expect(screen.queryByLabelText("Close notifications")).toBeNull();
    expect(document.activeElement).toBe(bell);
  });

  it("returns focus to the bell when the X closes the panel", async () => {
    const user = userEvent.setup();
    render(<NotificationBell />);
    const bell = screen.getByTitle("Notifications");

    await openPanel(user);
    await user.click(screen.getByLabelText("Close notifications"));

    expect(screen.queryByLabelText("Close notifications")).toBeNull();
    expect(document.activeElement).toBe(bell);
  });

  it("keeps Escape from reaching window listeners while open", async () => {
    const user = userEvent.setup();
    const onWindowKeyDown = jest.fn();
    window.addEventListener("keydown", onWindowKeyDown);
    try {
      render(<NotificationBell />);
      await openPanel(user);
      await user.keyboard("{Escape}");
      expect(onWindowKeyDown).not.toHaveBeenCalled();

      // Closed: Escape is no longer the bell's to consume.
      await user.keyboard("{Escape}");
      expect(onWindowKeyDown).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener("keydown", onWindowKeyDown);
    }
  });
});
