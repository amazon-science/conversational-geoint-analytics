/**
 * Tests for ChatInput streaming behavior (#158, #166).
 *
 * Verifies:
 * - Textarea is enabled when a different chat is streaming (#158)
 * - Stop button appears during streaming and fires interruptStream (#166)
 * - Send button returns after stream ends
 * - Escape key triggers interruptStream (#166)
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ChatInput } from "@/components/chat/input/chat-input";

const mockInterruptStream = jest.fn();
const mockInterruptChat = jest.fn();
const mockStartMessageGeneration = jest.fn();

const mockStoreState: Record<string, any> = {
  startMessageGeneration: mockStartMessageGeneration,
  interruptStream: mockInterruptStream,
  interruptChat: mockInterruptChat,
  isStreaming: false,
  currentStreamingId: null,
  messages: {},
  activeMessagePath: {},
  activeGenerationChats: {},
  activeGenerations: new Set(),
  createChat: jest.fn(),
  // Store-owned queued submission (#491)
  queuedSubmissions: {} as Record<string, any>,
  enqueueQueuedSubmission: jest.fn((chatId: string, submission: any) => {
    mockStoreState.queuedSubmissions = {
      ...mockStoreState.queuedSubmissions,
      [chatId]: submission,
    };
    return true;
  }),
  updateQueuedSubmissionStatus: jest.fn(),
  dequeueQueuedSubmission: jest.fn(),
};

jest.mock("@/lib/store/message/message-slice", () => ({
  useMessageStore: Object.assign(
    jest.fn((selector?: (s: any) => any) =>
      selector ? selector(mockStoreState) : mockStoreState,
    ),
    { getState: jest.fn(() => mockStoreState) },
  ),
}));

jest.mock("@/lib/store/index", () => ({
  useStore: jest.fn(() => null),
  useWorkspaceStore: jest.fn(() => null),
  useSelectionStore: jest.fn(() => []),
  useCapabilityStore: jest.fn(() => ({})),
}));

jest.mock("@/lib/store/chat-ui-slice", () => ({
  useChatUIStore: Object.assign(jest.fn(() => null), {
    getState: jest.fn(() => ({})),
  }),
}));

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({ workspace: null }),
}));

jest.mock("@/hooks/use-user-profile", () => ({
  useUserProfile: () => ({ userProfile: { id: "user-1" } }),
}));

jest.mock("@/components/rendering/rendering-context", () => ({
  useRenderingPreferences: () => ({}),
}));

jest.mock("@/components/ui/icon-button", () => {
  const MockIconButton = React.forwardRef(({ children, label, ...props }: any, ref: any) => (
    <button ref={ref} aria-label={label} {...props}>{children}</button>
  ));
  MockIconButton.displayName = "MockIconButton";
  return { IconButton: MockIconButton };
});

jest.mock("@/components/ui/textarea", () => {
  const MockTextarea = React.forwardRef((props: any, ref: any) => (
    <textarea ref={ref} {...props} />
  ));
  MockTextarea.displayName = "MockTextarea";
  return { Textarea: MockTextarea };
});

jest.mock("@/lib/utils", () => ({
  cn: (...args: unknown[]) => args.filter(Boolean).join(" "),
}));

// lucide-react global mock doesn't include all icons ChatInput uses
jest.mock("lucide-react", () => {
  const R = require("react");
  const icon = (name: string) => {
    const Icon = R.forwardRef((props: any, ref: any) =>
      R.createElement("svg", { ref, "data-testid": `icon-${name}`, ...props }),
    );
    Icon.displayName = `Icon${name}`;
    return Icon;
  };
  return new Proxy({}, { get: (_t, prop: string) => icon(prop) });
});

function renderChatInput(chatId?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ChatInput chatId={chatId} />
    </QueryClientProvider>,
  );
}

function setStreaming(chatId: string | null) {
  if (chatId) {
    mockStoreState.isStreaming = true;
    mockStoreState.currentStreamingId = "msg-streaming";
    mockStoreState.messages = { "msg-streaming": { chat_id: chatId } };
    mockStoreState.activeGenerationChats = { "msg-streaming": chatId };
    mockStoreState.activeGenerations = new Set(["msg-streaming"]);
  } else {
    mockStoreState.isStreaming = false;
    mockStoreState.currentStreamingId = null;
    mockStoreState.messages = {};
    mockStoreState.activeGenerationChats = {};
    mockStoreState.activeGenerations = new Set();
  }
}

beforeEach(() => {
  jest.clearAllMocks();
  mockStoreState.queuedSubmissions = {};
  setStreaming(null);
});

// ---------------------------------------------------------------------------
// #158 — chat-scoped streaming
// ---------------------------------------------------------------------------

describe("#158 — textarea stays enabled during streaming (queue support)", () => {
  it("textarea is enabled when current chat is NOT streaming", () => {
    setStreaming(null);
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    expect(textarea).not.toBeDisabled();
  });

  it("textarea remains enabled when current chat IS streaming (user can type queued message)", () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    expect(textarea).not.toBeDisabled();
  });

  it("textarea is enabled when a DIFFERENT chat is streaming", () => {
    setStreaming("chat-other");
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    expect(textarea).not.toBeDisabled();
  });

  it("textarea is enabled when chatId is undefined and nothing is streaming", () => {
    setStreaming(null);
    renderChatInput(undefined);

    const textarea = screen.getByPlaceholderText(/Ask/);
    expect(textarea).not.toBeDisabled();
  });

  it("submitting while streaming queues the message and clears input", async () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    fireEvent.change(textarea, { target: { value: "queued follow-up" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    // Enqueue runs through the async submit handler (#491)
    await waitFor(() =>
      expect(mockStoreState.enqueueQueuedSubmission).toHaveBeenCalledWith(
        "chat-1",
        expect.objectContaining({
          parts: [{ part_kind: "text", content: "queued follow-up" }],
          status: "queued",
        }),
        expect.anything(),
      ),
    );
    // Input should be cleared (message was queued)
    expect(textarea).toHaveValue("");
    // Queued indicator should appear
    expect(screen.getByText("Queued")).toBeInTheDocument();
    // Component never dispatched — release is store-owned (#491)
    expect(mockStartMessageGeneration).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// #166 — stop button
// ---------------------------------------------------------------------------

describe("#166 — stop button replaces send button during streaming", () => {
  it("shows send button when not streaming", () => {
    setStreaming(null);
    renderChatInput("chat-1");

    expect(screen.getByLabelText("Send message")).toBeInTheDocument();
    expect(screen.queryByLabelText("Stop generating")).not.toBeInTheDocument();
  });

  it("shows stop button when streaming", () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    expect(screen.getByLabelText("Stop generating")).toBeInTheDocument();
    expect(screen.queryByLabelText("Send message")).not.toBeInTheDocument();
  });

  it("clicking stop button calls interruptStream", () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    fireEvent.click(screen.getByLabelText("Stop generating"));
    expect(mockInterruptChat).toHaveBeenCalledTimes(1);
  });

  it("Escape key calls interruptStream when streaming", () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    fireEvent.keyDown(textarea, { key: "Escape" });
    expect(mockInterruptChat).toHaveBeenCalledTimes(1);
  });

  it("Escape key does NOT call interruptStream when not streaming", () => {
    setStreaming(null);
    renderChatInput("chat-1");

    const textarea = screen.getByPlaceholderText(/Ask/);
    fireEvent.keyDown(textarea, { key: "Escape" });
    expect(mockInterruptChat).not.toHaveBeenCalled();
  });

  it("stop button has accessible aria-label", () => {
    setStreaming("chat-1");
    renderChatInput("chat-1");

    const stopBtn = screen.getByLabelText("Stop generating");
    expect(stopBtn).toBeInTheDocument();
  });
});
