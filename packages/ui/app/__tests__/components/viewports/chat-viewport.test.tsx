/**
 * ChatViewport contract (components/viewports/chat-viewport.tsx)
 *
 * A viewport-registry component (props: { id, state }) that routes between
 * the chat list and a single conversation based on `state.chatId`, and
 * persists navigation by writing partial state to the viewport store via
 * setViewportState(id, ...):
 *
 *  - chatId absent/null: renders ChatList; selecting a conversation writes
 *    { chatId: <selected id> }.
 *  - chatId "new": renders the Chat surface with a "New Chat" header title;
 *    the title is NOT editable (no onTitleChange for unsaved chats).
 *  - chatId = existing id: header shows that chat's title from the message
 *    store (falling back to "Chat" when the id is unknown or the title is
 *    empty); double-clicking the title opens an inline editor and committing
 *    a new value dispatches updateChatTitle(client, chatId, newTitle).
 *  - Back button: writes { chatId: null } -> returns to ChatList.
 *  - "New" header action: writes { chatId: "new" } -> header becomes
 *    "New Chat".
 *  - When the embedded Chat creates a real session (first message sent from
 *    a "new" chat), onChatChange persists { chatId: <new id> }.
 *
 * Boundaries mocked: the @fangorn/react client (network), auth (session),
 * the zustand message store (store boundary for component tests),
 * next/navigation + next-themes + matchMedia (browser/router boundaries
 * required by the embedded ChatHeader). The real viewport store, ChatList,
 * Chat, ChatInput and DetailHeader are used.
 */

import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

// matchMedia (useMediaQuery in ChatHeader / DocumentSidebar)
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

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush }),
  usePathname: () => "/",
}));

jest.mock("next-themes", () => ({
  useTheme: () => ({ resolvedTheme: "light" }),
}));

const mockClient = {
  workspace: "ws-1",
};
jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: { id: "user-1", name: "Ana Lyst", email: "ana@example.com" },
    isLoading: false,
    isAuthenticated: true,
    logout: jest.fn(),
  }),
}));

// Zustand message store — mocked at the component boundary with a
// selector-aware implementation so both `useMessageStore((s) => ...)` and
// bare `useMessageStore()` destructuring work.
type AnyState = Record<string, any>;

const mockUpdateChatTitle = jest.fn().mockResolvedValue(undefined);
const mockFetchChats = jest.fn().mockResolvedValue(undefined);
const mockFetchMessages = jest.fn().mockResolvedValue(undefined);
const mockCreateChat = jest.fn();
const mockStartMessageGeneration = jest.fn().mockResolvedValue(undefined);

let storeState: AnyState;

function baseStoreState(): AnyState {
  return {
    chats: [],
    isLoadingChats: false,
    fetchChats: mockFetchChats,
    updateChatTitle: mockUpdateChatTitle,
    messages: {},
    activeMessagePath: {},
    activeGenerationChats: {},
    activeGenerations: new Set(),
    chatDocuments: {},
    eventTimeline: {},
    fetchMessages: mockFetchMessages,
    checkAndResumeActiveGenerations: jest.fn(),
    createChat: mockCreateChat,
    startMessageGeneration: mockStartMessageGeneration,
    interruptStream: jest.fn(),
    interruptChat: jest.fn(),
    getMessageSiblings: jest.fn(() => []),
    clearMessages: jest.fn(),
  };
}

jest.mock("@/lib/store/message/message-slice", () => ({
  useMessageStore: Object.assign(
    jest.fn((selector?: (s: AnyState) => unknown) =>
      selector ? selector(storeState) : storeState,
    ),
    { getState: jest.fn(() => storeState) },
  ),
}));

// The shared lucide-react manual mock lacks some icons used by the chat
// surface — extend it with a Proxy fallback rather than replacing it.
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
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Fixtures ----------------------------------------------------------------

const VIEWPORT_ID = "vp-chat";

function chat(id: string, title: string) {
  const ts = "2026-07-01T00:00:00Z";
  return { chat_id: id, title, updated_at: ts, created_at: ts };
}

function seedLayout(state: Record<string, unknown> = {}) {
  const layout: LayoutNode = {
    type: "viewport",
    id: VIEWPORT_ID,
    viewport: "chat",
    state,
  } as LayoutNode;
  useViewportStore.setState({ layout });
}

function nodeState(): Record<string, unknown> | undefined {
  const node = findNode(useViewportStore.getState().layout, VIEWPORT_ID);
  return node && node.type === "viewport" ? node.state : undefined;
}

/** Renders the viewport wired to the real store so navigation re-renders. */
function Harness() {
  const layout = useViewportStore((s) => s.layout);
  const node = findNode(layout, VIEWPORT_ID);
  const state = node && node.type === "viewport" ? node.state : undefined;
  return <ChatViewport id={VIEWPORT_ID} state={state} />;
}

function renderViewport(state: Record<string, unknown> = {}) {
  seedLayout(state);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <Harness />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  storeState = baseStoreState();
  mockFetchChats.mockResolvedValue(undefined);
  mockFetchMessages.mockResolvedValue(undefined);
  mockUpdateChatTitle.mockResolvedValue(undefined);
});

// --- List mode (no chatId) ----------------------------------------------------

describe("ChatViewport — list mode", () => {
  it("renders the chat list when no chatId is set", () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport();

    expect(screen.getByText("Dark vessel hunt")).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText("Search conversations..."),
    ).toBeInTheDocument();
  });

  it("shows the empty state with no conversations", () => {
    renderViewport();
    expect(screen.getByText("No conversations yet")).toBeInTheDocument();
  });

  it("selecting a conversation persists { chatId } and opens it", async () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport();

    await userEvent.click(screen.getByText("Dark vessel hunt"));

    expect(nodeState()).toEqual({ chatId: "c-1" });
    // Now in conversation mode: header shows the chat's title, list is gone
    expect(
      screen.queryByPlaceholderText("Search conversations..."),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Dark vessel hunt")).toBeInTheDocument();
  });
});

// --- Conversation mode ---------------------------------------------------------

describe("ChatViewport — conversation mode", () => {
  it("shows 'New Chat' as the title for the new-chat sentinel", () => {
    renderViewport({ chatId: "new" });
    expect(screen.getByText("New Chat")).toBeInTheDocument();
  });

  it("does not allow editing the title of an unsaved (new) chat", async () => {
    renderViewport({ chatId: "new" });
    fireEvent.doubleClick(screen.getByText("New Chat"));
    // No inline editor appears
    expect(screen.queryByDisplayValue("New Chat")).not.toBeInTheDocument();
    expect(mockUpdateChatTitle).not.toHaveBeenCalled();
  });

  // The DetailHeader is the row containing the back (ArrowLeft) button;
  // "Chat" also appears elsewhere (e.g. mode switcher), so scope to it.
  function headerTitle(): string | null | undefined {
    const header = screen
      .getByLabelText("ArrowLeft")
      .closest("button")!.parentElement!;
    return within(header).getAllByText(/./, { selector: "span" })[0]
      ?.textContent;
  }

  it("falls back to 'Chat' when the chat id is unknown to the store", () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport({ chatId: "c-unknown" });
    expect(headerTitle()).toBe("Chat");
  });

  it("falls back to 'Chat' when the chat exists but has an empty title", () => {
    storeState.chats = [chat("c-1", "")];
    renderViewport({ chatId: "c-1" });
    expect(headerTitle()).toBe("Chat");
  });

  it("back button returns to the list and clears chatId", async () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport({ chatId: "c-1" });

    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);

    expect(nodeState()).toEqual({ chatId: null });
    expect(
      screen.getByPlaceholderText("Search conversations..."),
    ).toBeInTheDocument();
  });

  it("the New header action switches to the new-chat sentinel", async () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport({ chatId: "c-1" });

    await userEvent.click(screen.getByRole("button", { name: /New/ }));

    expect(nodeState()).toEqual({ chatId: "new" });
    expect(screen.getByText("New Chat")).toBeInTheDocument();
  });

  it("double-clicking the title edits it and commits via updateChatTitle", async () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport({ chatId: "c-1" });

    fireEvent.doubleClick(screen.getByText("Dark vessel hunt"));
    const input = screen.getByDisplayValue("Dark vessel hunt");
    fireEvent.change(input, { target: { value: "Renamed hunt" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(mockUpdateChatTitle).toHaveBeenCalledWith(
      mockClient,
      "c-1",
      "Renamed hunt",
    );
    // Editor closes; header shows the (store-provided) title again
    await waitFor(() =>
      expect(
        screen.queryByDisplayValue("Renamed hunt"),
      ).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Dark vessel hunt")).toBeInTheDocument();
  });
});

// --- onChatChange (new chat created by the embedded Chat) ----------------------

describe("ChatViewport — chat creation flow", () => {
  it("persists the real chat id once the first message creates a session", async () => {
    mockCreateChat.mockResolvedValue(chat("c-created", "Hello there"));
    renderViewport({ chatId: "new" });

    const textarea = screen.getByPlaceholderText(/Ask/);
    fireEvent.change(textarea, { target: { value: "Hello there" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    await waitFor(() => expect(nodeState()).toEqual({ chatId: "c-created" }));
    expect(mockStartMessageGeneration).toHaveBeenCalled();
  });

  it("fetches messages for an existing chat on mount", async () => {
    storeState.chats = [chat("c-1", "Dark vessel hunt")];
    renderViewport({ chatId: "c-1" });
    await waitFor(() =>
      expect(mockFetchMessages).toHaveBeenCalledWith(mockClient, "c-1"),
    );
    // Sanity: conversation surface is rendered
    expect(screen.getByPlaceholderText(/Ask/)).toBeInTheDocument();
  });
});
