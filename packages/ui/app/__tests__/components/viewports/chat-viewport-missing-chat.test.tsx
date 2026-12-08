/**
 * Stale chat: opening a chat whose GET returns 404 (deleted elsewhere)
 * recovers the viewport to the chat list.
 *
 * Uses the REAL message store and the real ChatViewport / Chat / ChatList, so
 * the whole path is exercised: fetchMessages sees the 404, forgets the chat
 * and marks it missing; the viewport goes back to the list; the list
 * refetches and the chat is gone. Only the network client, auth and browser
 * APIs are mocked.
 *
 * Contract:
 *  - one chat GET, no retries (a 404 never arms useChatMessages' retry);
 *  - viewport state returns to { chatId: null } and the list renders;
 *  - the chat row is gone, before and after the list refetch;
 *  - no console.error, and no sign-out (no logout, no auth:logout event).
 */

import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    addListener: jest.fn(),
    removeListener: jest.fn(),
    dispatchEvent: jest.fn(),
    onchange: null,
  }),
});

jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock("@/lib/store/workspace-slice", () => ({
  useWorkspaceStore: Object.assign(
    jest.fn((selector?: (s: Record<string, unknown>) => unknown) => {
      const state = { activeWorkspaceId: null };
      return selector ? selector(state) : state;
    }),
    { getState: () => ({ activeWorkspaceId: null }) },
  ),
}));

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn() }),
  usePathname: () => "/",
}));

jest.mock("next-themes", () => ({
  useTheme: () => ({ resolvedTheme: "light" }),
}));

const mockToast = jest.fn();
jest.mock("@/components/ui/use-toast", () => ({
  toast: (...args: unknown[]) => mockToast(...args),
}));

const mockLogout = jest.fn();
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: { id: "user-1", name: "Ana Lyst", email: "ana@example.com" },
    isLoading: false,
    isAuthenticated: true,
    logout: mockLogout,
  }),
}));

const STALE_ID = "c-deleted";
const KEPT_ID = "c-kept";

function chat(id: string, title: string): ChatSession {
  const ts = "2026-07-01T00:00:00Z";
  return {
    chat_id: id,
    title,
    updated_at: ts,
    created_at: ts,
  } as unknown as ChatSession;
}

const mockGetChat = jest.fn();
const mockGetChats = jest.fn();
const mockClient = {
  workspace: "ws-1",
  entmoot: {
    getChat: (...args: unknown[]) => mockGetChat(...args),
    getChats: (...args: unknown[]) => mockGetChats(...args),
    listExecutions: jest.fn().mockResolvedValue({ items: [] }),
  },
};
jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const fallback = (name: string) => {
    const Icon = ReactLib.forwardRef((props: object, ref: unknown) =>
      ReactLib.createElement("svg", {
        ref,
        "data-testid": `lucide-${name.toLowerCase()}`,
        "aria-label": name,
        ...props,
      }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return new Proxy(actual, {
    get: (target, prop) =>
      prop in target ? target[prop as string] : fallback(String(prop)),
  });
});

import { ChatViewport } from "@/components/viewports/chat-viewport";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";
import type { ChatSession } from "@/lib/types";

// --- Helpers -----------------------------------------------------------------

const VIEWPORT_ID = "vp-chat";

function nodeState(): Record<string, unknown> | undefined {
  const node = findNode(useViewportStore.getState().layout, VIEWPORT_ID);
  return node && node.type === "viewport" ? node.state : undefined;
}

function Harness() {
  const layout = useViewportStore((s) => s.layout);
  const node = findNode(layout, VIEWPORT_ID);
  const state = node && node.type === "viewport" ? node.state : undefined;
  return <ChatViewport id={VIEWPORT_ID} state={state} />;
}

function renderOpenChat(chatId: string) {
  useViewportStore.setState({
    layout: {
      type: "viewport",
      id: VIEWPORT_ID,
      viewport: "chat",
      state: { chatId },
    } as LayoutNode,
  });
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <Harness />
    </QueryClientProvider>,
  );
}

let consoleErrorSpy: jest.SpyInstance;
let logoutEvents: number;
const onLogout = () => {
  logoutEvents += 1;
};

beforeEach(() => {
  jest.clearAllMocks();
  logoutEvents = 0;
  window.addEventListener("auth:logout", onLogout);
  consoleErrorSpy = jest.spyOn(console, "error").mockImplementation();
  // The row is still visible locally: the list was fetched before the chat
  // was deleted out of band.
  useMessageStore.setState({
    chats: [chat(STALE_ID, "Deleted elsewhere"), chat(KEPT_ID, "Still here")],
    messages: {},
    messagesByChat: {},
    activeMessagePath: {},
    missingChatIds: {},
    isLoadingChats: false,
  });
  mockGetChat.mockRejectedValue(
    Object.assign(new Error("Chat not found"), {
      name: "NotFoundError",
      status: 404,
    }),
  );
  // The server's list no longer has the deleted chat.
  mockGetChats.mockResolvedValue({ chats: [chat(KEPT_ID, "Still here")] });
});

afterEach(async () => {
  jest.useRealTimers();
  // Let any list fetch settle: fetchChats dedupes in-flight requests at
  // module scope, so a fetch left pending would swallow the next test's.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  window.removeEventListener("auth:logout", onLogout);
  consoleErrorSpy.mockRestore();
});

// --- Tests -------------------------------------------------------------------

describe("ChatViewport — a chat that no longer exists", () => {
  it("recovers to the list and drops the chat once the list refetches", async () => {
    renderOpenChat(STALE_ID);

    await waitFor(() => expect(nodeState()).toEqual({ chatId: null }));
    expect(
      screen.getByPlaceholderText("Search conversations..."),
    ).toBeInTheDocument();
    expect(mockGetChat).toHaveBeenCalledWith(STALE_ID);

    // The list refetched on mount and the stale row is gone.
    await waitFor(() => expect(mockGetChats).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByText("Still here")).toBeInTheDocument(),
    );
    expect(screen.queryByText("Deleted elsewhere")).not.toBeInTheDocument();
    expect(
      useMessageStore.getState().chats.map((c) => c.chat_id),
    ).toEqual([KEPT_ID]);

    // The user is told why the view changed.
    expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Conversation not found" }),
    );
  });

  it("drops the row locally even before the list refetch lands", async () => {
    // Hold the list refetch open.
    let releaseList: (value: unknown) => void = () => {};
    mockGetChats.mockReturnValue(
      new Promise((resolve) => {
        releaseList = resolve;
      }),
    );
    renderOpenChat(STALE_ID);

    await waitFor(() => expect(nodeState()).toEqual({ chatId: null }));
    await waitFor(() => expect(mockGetChats).toHaveBeenCalled());
    // The list is still loading, but the store has already dropped the row.
    expect(
      useMessageStore.getState().chats.map((c) => c.chat_id),
    ).toEqual([KEPT_ID]);
    expect(useMessageStore.getState().missingChatIds).toEqual({
      [STALE_ID]: true,
    });

    // Settle the refetch so its in-flight dedupe entry clears.
    await act(async () => {
      releaseList({ chats: [chat(KEPT_ID, "Still here")] });
    });
  });

  it("does not retry the chat GET", async () => {
    jest.useFakeTimers();
    renderOpenChat(STALE_ID);

    await act(async () => {
      await Promise.resolve();
    });
    // Well past useChatMessages' whole retry budget (1s + 2s + 3s).
    await act(async () => {
      jest.advanceTimersByTime(10_000);
    });

    expect(mockGetChat).toHaveBeenCalledTimes(1);
    expect(nodeState()).toEqual({ chatId: null });
  });

  it("logs no console error and does not sign the user out", async () => {
    renderOpenChat(STALE_ID);

    await waitFor(() => expect(nodeState()).toEqual({ chatId: null }));
    await waitFor(() => expect(mockGetChats).toHaveBeenCalled());

    expect(consoleErrorSpy).not.toHaveBeenCalled();
    expect(mockLogout).not.toHaveBeenCalled();
    expect(logoutEvents).toBe(0);
  });

  it("keeps an existing chat open when its GET succeeds", async () => {
    mockGetChat.mockResolvedValue({ chat_id: KEPT_ID, messages: [] });
    renderOpenChat(KEPT_ID);

    await waitFor(() => expect(mockGetChat).toHaveBeenCalledWith(KEPT_ID));
    await act(async () => {
      await Promise.resolve();
    });
    expect(nodeState()).toEqual({ chatId: KEPT_ID });
    expect(useMessageStore.getState().missingChatIds).toEqual({});
    expect(mockToast).not.toHaveBeenCalled();
  });
});
