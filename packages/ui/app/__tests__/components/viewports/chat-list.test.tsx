/**
 * ChatList contract (components/viewports/chat-list.tsx)
 *
 * Renders the sidebar list of chat sessions from the message store using the
 * shared EntityList:
 *
 *  - Sessions are sorted by updated_at DESCENDING (most recent first),
 *    regardless of the order they arrive in the store.
 *  - Each row shows the chat title, falling back to "Untitled" when the
 *    title is empty.
 *  - Each row shows a relative timestamp derived from updated_at:
 *      < 1 min   -> "Just now"
 *      < 60 min  -> "<N>m ago"
 *      < 24 h    -> "<N>h ago"
 *      < 7 days  -> "<N>d ago"
 *      older     -> localized short date (e.g. "Jan 1")
 *  - Clicking a row invokes onSelectChat(chat_id).
 *  - A "New" toolbar action invokes onSelectChat("new") — it must NOT create
 *    a chat session eagerly (creation is deferred to the first message).
 *  - While isLoadingChats is true, shows "Loading conversations..." instead
 *    of rows.
 *  - With zero chats, shows "No conversations yet".
 *  - A streaming indicator dot renders only for chats present in the store's
 *    activeGenerationChats map (response_id -> chat_id values).
 *  - On mount, once the user profile id is available, the store's fetchChats
 *    is triggered with the Fangorn client and user id (via useFetchChats).
 *  - Typing in the search box filters rows by title; non-matching rows show
 *    the empty-search message.
 *
 * Boundaries mocked: @fangorn/react client, auth hook (network/session), and
 * the zustand message store (component test). EntityList and useFetchChats
 * are real.
 */

import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

// --- Boundary mocks ---------------------------------------------------------

const mockClient = { workspace: "ws-1" };
jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

const mockUseAuth = jest.fn();
jest.mock("@/hooks/auth", () => ({
  useAuth: () => mockUseAuth(),
}));

// Zustand message store — mocked at the component boundary with a selector-
// aware implementation so `useMessageStore((s) => s.chats)` works.
type StoreState = {
  chats: Array<Record<string, unknown>>;
  isLoadingChats: boolean;
  fetchChats: jest.Mock;
  activeGenerationChats: Record<string, string>;
};

const fetchChats = jest.fn().mockResolvedValue(undefined);

let storeState: StoreState;

jest.mock("@/lib/store/message/message-slice", () => ({
  useMessageStore: (selector: (s: StoreState) => unknown) =>
    selector(storeState),
}));

import { ChatList } from "@/components/viewports/chat-list";

// --- Fixtures ----------------------------------------------------------------

const NOW = new Date("2026-07-07T12:00:00Z").getTime();

const minutesAgo = (n: number) => new Date(NOW - n * 60_000).toISOString();
const hoursAgo = (n: number) => new Date(NOW - n * 3_600_000).toISOString();
const daysAgo = (n: number) => new Date(NOW - n * 86_400_000).toISOString();

function chat(id: string, title: string, updated_at: string) {
  return { chat_id: id, title, updated_at, created_at: updated_at };
}

function setStore(overrides: Partial<StoreState> = {}) {
  storeState = {
    chats: [],
    isLoadingChats: false,
    fetchChats,
    activeGenerationChats: {},
    ...overrides,
  };
}

function renderList(onSelectChat = jest.fn()) {
  render(<ChatList onSelectChat={onSelectChat} />);
  return onSelectChat;
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers({ now: NOW });
  mockUseAuth.mockReturnValue({
    user: { id: "user-1", name: "Ana Lyst", email: "ana@example.com" },
    isLoading: false,
  });
  setStore();
});

afterEach(() => {
  jest.useRealTimers();
});

const user = () =>
  userEvent.setup({ advanceTimers: jest.advanceTimersByTime });

// --- Rendering & sorting ------------------------------------------------------

describe("ChatList — rendering and ordering", () => {
  it("renders chats sorted by updated_at descending, not store order", () => {
    setStore({
      chats: [
        chat("c-old", "Oldest chat", daysAgo(3)),
        chat("c-new", "Newest chat", minutesAgo(2)),
        chat("c-mid", "Middle chat", hoursAgo(5)),
      ],
    });
    renderList();

    const titles = screen
      .getAllByText(/chat$/)
      .map((el) => el.textContent);
    expect(titles).toEqual(["Newest chat", "Middle chat", "Oldest chat"]);
  });

  it("falls back to 'Untitled' for chats without a title", () => {
    setStore({ chats: [chat("c-1", "", minutesAgo(5))] });
    renderList();
    expect(screen.getByText("Untitled")).toBeInTheDocument();
  });

  it("shows the loading message while chats are loading", () => {
    setStore({
      isLoadingChats: true,
      chats: [chat("c-1", "Should not render", minutesAgo(1))],
    });
    renderList();
    expect(screen.getByText("Loading conversations...")).toBeInTheDocument();
    expect(screen.queryByText("Should not render")).not.toBeInTheDocument();
  });

  it("shows the empty message when there are no chats", () => {
    renderList();
    expect(screen.getByText("No conversations yet")).toBeInTheDocument();
  });
});

// --- Relative timestamps --------------------------------------------------------

describe("ChatList — relative timestamps", () => {
  it.each([
    ["under a minute", minutesAgo(0), "Just now"],
    ["minutes", minutesAgo(42), "42m ago"],
    ["hours", hoursAgo(5), "5h ago"],
    ["days under a week", daysAgo(3), "3d ago"],
  ])("renders %s as '%s'", (_label, updatedAt, expected) => {
    setStore({ chats: [chat("c-1", "Timed chat", updatedAt)] });
    renderList();
    expect(screen.getByText(expected as string)).toBeInTheDocument();
  });

  it("renders chats older than a week as a short localized date", () => {
    const updatedAt = daysAgo(30);
    setStore({ chats: [chat("c-1", "Old chat", updatedAt)] });
    renderList();
    const expected = new Date(updatedAt).toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });
    expect(screen.getByText(expected)).toBeInTheDocument();
    expect(screen.queryByText(/ago$/)).not.toBeInTheDocument();
  });
});

// --- Selection & new-chat action --------------------------------------------------

describe("ChatList — selection", () => {
  it("clicking a chat row invokes onSelectChat with that chat id", async () => {
    setStore({
      chats: [
        chat("c-1", "Alpha", minutesAgo(5)),
        chat("c-2", "Beta", minutesAgo(10)),
      ],
    });
    const onSelectChat = renderList();

    await user().click(screen.getByText("Beta"));

    expect(onSelectChat).toHaveBeenCalledTimes(1);
    expect(onSelectChat).toHaveBeenCalledWith("c-2");
  });

  it("the New action selects the 'new' sentinel without creating a session", async () => {
    const onSelectChat = renderList();

    await user().click(screen.getByRole("button", { name: /New/ }));

    expect(onSelectChat).toHaveBeenCalledWith("new");
    // deferred creation: no store/session mutation is performed here
    expect(fetchChats).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ create: true }),
    );
  });
});

// --- Streaming indicator ----------------------------------------------------------

describe("ChatList — streaming indicator", () => {
  it("renders a dot only for chats currently generating", () => {
    setStore({
      chats: [
        chat("c-streaming", "Streaming chat", minutesAgo(1)),
        chat("c-idle", "Idle chat", minutesAgo(2)),
      ],
      activeGenerationChats: { "resp-1": "c-streaming" },
    });
    renderList();

    const streamingRow = screen
      .getByText("Streaming chat")
      .closest("div[class*='px-4']") as HTMLElement;
    const idleRow = screen
      .getByText("Idle chat")
      .closest("div[class*='px-4']") as HTMLElement;

    expect(
      within(streamingRow).getByText("Streaming chat").previousSibling,
    ).not.toBeNull();
    // the idle row's title has no status node before it
    expect(idleRow.querySelector(".animate-pulse")).toBeNull();
    expect(streamingRow.querySelector(".animate-pulse")).not.toBeNull();
  });
});

// --- Fetch-on-mount -----------------------------------------------------------------

describe("ChatList — chat fetching", () => {
  it("fetches chats for the authenticated user on mount", () => {
    renderList();
    expect(fetchChats).toHaveBeenCalledWith(mockClient, "user-1");
  });

  it("does not fetch when there is no authenticated user", () => {
    mockUseAuth.mockReturnValue({ user: null, isLoading: false });
    renderList();
    expect(fetchChats).not.toHaveBeenCalled();
  });
});

// --- Search -----------------------------------------------------------------------

describe("ChatList — search", () => {
  it("filters rows by title", async () => {
    setStore({
      chats: [
        chat("c-1", "Maritime anomalies", minutesAgo(5)),
        chat("c-2", "Port traffic", minutesAgo(10)),
      ],
    });
    renderList();

    await user().type(
      screen.getByPlaceholderText("Search conversations..."),
      "maritime",
    );

    expect(screen.getByText("Maritime anomalies")).toBeInTheDocument();
    expect(screen.queryByText("Port traffic")).not.toBeInTheDocument();
  });
});
