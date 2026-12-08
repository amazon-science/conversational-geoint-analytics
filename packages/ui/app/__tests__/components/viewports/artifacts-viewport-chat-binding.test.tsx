/**
 * ArtifactsViewport ↔ open-conversation binding
 * (components/viewports/artifacts-viewport.tsx)
 *
 * The artifacts panel scopes itself to the conversation a chat viewport has
 * open. That conversation lives in the chat viewport's own state inside the
 * layout store, so:
 *  - a chat viewport with a chatId -> that chat's artifacts (plus untagged
 *    ones), the create-prompt empty message, and new artifacts tagged with it;
 *  - chatId "new" (an unsent conversation) -> a chat IS open, but there is no
 *    chat id yet to filter or tag by;
 *  - two chats side by side -> the ACTIVE pane's conversation wins, else the
 *    first in layout order (resolveTargetMapId's rule);
 *  - a popped-out chat -> its conversation, recorded through the same store call
 *    a layout pane makes;
 *  - no chat viewport with a conversation -> the select-a-chat message.
 *
 * The tag and the filter come from the SAME resolver (lib/store/open-chat.ts),
 * so an agent-created artifact is scoped by the write path, not by a hand-set
 * field — a filter that cannot discriminate on real data is not a binding.
 */

import React from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// --- Boundary mocks ---------------------------------------------------------

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({ xylem: { getWorkspaceObject: jest.fn() } }),
}));

// `marked` ships ESM-only and jest's transform ignores node_modules.
jest.mock("marked", () => ({ marked: { parse: (src: string) => src } }));

/**
 * EntityList windows its rows through react-window, which needs real layout
 * measurement. Stub it to the props that carry the binding under test: the
 * scoped item list, the empty message, and the toolbar's "New" action.
 */
let lastListProps: Record<string, any> | null = null;

jest.mock("@/components/ui/entity-list", () => {
  const ReactActual = jest.requireActual("react");
  return {
    EntityList: (props: Record<string, any>) => {
      lastListProps = props;
      return ReactActual.createElement(
        "div",
        null,
        ReactActual.createElement(
          "span",
          { "data-testid": "empty-message" },
          props.emptyMessage,
        ),
        ...props.items.map((item: any) =>
          ReactActual.createElement(
            "span",
            { key: props.getKey(item) },
            props.getTitle(item),
          ),
        ),
      );
    },
    EntityListBadge: () => null,
  };
});

import { ArtifactsViewport } from "@/components/viewports/artifacts-viewport";
import { onArtifactEvent } from "@/lib/store/message/message-handlers";
import { useChatUIStore, type Artifact } from "@/lib/store/chat-ui-slice";
import {
  useViewportStore,
  FLOATING_VIEWPORT_ID,
} from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

const NO_CHAT_MESSAGE = "Select a chat to view generated artifacts.";
const CREATE_PROMPT_MESSAGE =
  "No artifacts yet. Create one or ask the model to generate a report.";

function makeArtifact(overrides: Partial<Artifact> = {}): Artifact {
  return {
    id: "art-1",
    title: "Threat Report",
    content: "body",
    type: "markdown",
    version: 1,
    persisted: false,
    ...overrides,
  };
}

/** A chat viewport beside the artifacts viewport — the workspace's split. */
function layoutWithChat(chatId?: string): LayoutNode {
  return {
    type: "split",
    id: "split-1",
    direction: "vertical",
    ratio: 0.5,
    children: [
      {
        type: "viewport",
        id: "vp-chat",
        viewport: "chat",
        state: chatId ? { chatId } : undefined,
      },
      { type: "viewport", id: "vp-artifacts", viewport: "artifacts" },
    ],
  };
}

/** Two chat panes side by side, left first in layout order. */
function layoutWithTwoChats(leftChatId: string, rightChatId: string): LayoutNode {
  return {
    type: "split",
    id: "split-1",
    direction: "vertical",
    ratio: 0.5,
    children: [
      {
        type: "viewport",
        id: "vp-chat-left",
        viewport: "chat",
        state: { chatId: leftChatId },
      },
      {
        type: "viewport",
        id: "vp-chat-right",
        viewport: "chat",
        state: { chatId: rightChatId },
      },
    ],
  };
}

function seedLayout(layout: LayoutNode) {
  useViewportStore.setState({
    layout,
    layoutHydrated: true,
    activeViewportId: null,
    floatingViewport: null,
  });
}

beforeEach(() => {
  lastListProps = null;
  useChatUIStore.setState({ artifacts: [], activeArtifactId: null });
  seedLayout(layoutWithChat());
});

/** onArtifactEvent needs a message-store get/set pair it does not use here. */
const noopGet = (() => ({})) as never;
const noopSet = (() => {}) as never;

function renderViewport() {
  return render(<ArtifactsViewport id="vp-artifacts" state={undefined} />);
}

describe("ArtifactsViewport open-conversation binding", () => {
  it("scopes artifacts to the conversation the chat viewport has open", () => {
    seedLayout(layoutWithChat("chat-1"));
    useChatUIStore.setState({
      artifacts: [
        makeArtifact({ id: "a", title: "Mine", chatId: "chat-1" }),
        makeArtifact({ id: "b", title: "Other Chat", chatId: "chat-2" }),
        makeArtifact({ id: "c", title: "Global" }),
      ],
    });
    renderViewport();

    expect(screen.getByText("Mine")).toBeInTheDocument();
    expect(screen.getByText("Global")).toBeInTheDocument();
    expect(screen.queryByText("Other Chat")).not.toBeInTheDocument();
  });

  it("does not tell the user to select a chat while a conversation is open", () => {
    seedLayout(layoutWithChat("chat-1"));
    renderViewport();

    expect(screen.getByTestId("empty-message")).toHaveTextContent(
      CREATE_PROMPT_MESSAGE,
    );
  });

  it("tags a newly created artifact with the open conversation", () => {
    seedLayout(layoutWithChat("chat-1"));
    renderViewport();

    act(() => lastListProps!.toolbarActions[0].onClick());

    expect(useChatUIStore.getState().artifacts[0]).toMatchObject({
      title: "Untitled",
      chatId: "chat-1",
    });
  });

  it("leaves an artifact created with no conversation open untagged", () => {
    // Untagged is what keeps it visible from every conversation — the
    // alternative would bind it to a chat the user never opened.
    renderViewport();

    act(() => lastListProps!.toolbarActions[0].onClick());

    const created = useChatUIStore.getState().artifacts[0];
    expect(created.title).toBe("Untitled");
    expect(created.chatId).toBeUndefined();
  });

  it("treats an unsent conversation as open but not as a chat id", () => {
    seedLayout(layoutWithChat("new"));
    useChatUIStore.setState({
      artifacts: [makeArtifact({ id: "a", title: "Mine", chatId: "chat-1" })],
    });
    renderViewport();

    // Open, so the message is the create prompt...
    expect(screen.getByTestId("empty-message")).toHaveTextContent(
      CREATE_PROMPT_MESSAGE,
    );
    // ...but "new" is not an id to scope by, so nothing is filtered out.
    expect(screen.getByText("Mine")).toBeInTheDocument();
  });

  it("binds to a popped-out chat as well as one in the layout", () => {
    // Driven the way the runtime produces it: pop the chat out, then let the
    // pane record its conversation the way ChatViewport does — under the id the
    // floating pane hands it (asserted end-to-end in
    // __tests__/components/viewport/floating-viewport.test.tsx). Hand-writing
    // floatingViewport.state instead certified a path the runtime could not
    // reach: the write was dropped, so a popped-out chat's conversation was
    // never recorded at all.
    useViewportStore.getState().popOutViewport("chat");
    act(() =>
      useViewportStore
        .getState()
        .setViewportState(FLOATING_VIEWPORT_ID, { chatId: "chat-floating" }),
    );
    useChatUIStore.setState({
      artifacts: [
        makeArtifact({ id: "a", title: "Mine", chatId: "chat-floating" }),
        makeArtifact({ id: "b", title: "Other Chat", chatId: "chat-2" }),
      ],
    });
    renderViewport();

    expect(screen.getByText("Mine")).toBeInTheDocument();
    expect(screen.queryByText("Other Chat")).not.toBeInTheDocument();
  });

  it("tags a popped-out chat's agent artifacts with ITS conversation", () => {
    // The write path and the filter must agree for a popped-out chat too: an
    // artifact the agent produces while the pane streams has to carry that
    // conversation, not land untagged.
    seedLayout(layoutWithChat("chat-in-layout"));
    useViewportStore.getState().popOutViewport("chat");
    act(() =>
      useViewportStore
        .getState()
        .setViewportState(FLOATING_VIEWPORT_ID, { chatId: "chat-floating" }),
    );

    act(() => {
      onArtifactEvent(noopGet, noopSet, {
        type: "artifact",
        artifact_id: "agent-1",
        title: "Agent Report",
        content: "body",
        response_id: "resp-1",
      } as never);
    });

    expect(useChatUIStore.getState().artifacts[0].chatId).toBe("chat-floating");
  });

  it("tags with the ACTIVE chat, not whichever is left-most", () => {
    // Two chats side by side: an artifact from the RIGHT pane used to be tagged
    // with the left pane's conversation (layout order alone), then vanished from
    // view as soon as the left chat switched. Same rule as resolveTargetMapId.
    seedLayout(layoutWithTwoChats("chat-left", "chat-right"));
    useViewportStore.setState({ activeViewportId: "vp-chat-right" });
    useChatUIStore.setState({
      artifacts: [
        makeArtifact({ id: "a", title: "From Right", chatId: "chat-right" }),
        makeArtifact({ id: "b", title: "From Left", chatId: "chat-left" }),
      ],
    });
    renderViewport();

    expect(screen.getByText("From Right")).toBeInTheDocument();
    expect(screen.queryByText("From Left")).not.toBeInTheDocument();

    act(() => lastListProps!.toolbarActions[0].onClick());
    expect(useChatUIStore.getState().artifacts[0]).toMatchObject({
      chatId: "chat-right",
    });
  });

  it("falls back to layout order when no chat pane is active", () => {
    // Nothing clicked yet (or the active pane is not a chat) — the first chat in
    // layout order still wins, so the binding is never simply absent.
    seedLayout(layoutWithTwoChats("chat-left", "chat-right"));
    useChatUIStore.setState({
      artifacts: [
        makeArtifact({ id: "a", title: "From Right", chatId: "chat-right" }),
        makeArtifact({ id: "b", title: "From Left", chatId: "chat-left" }),
      ],
    });
    renderViewport();

    expect(screen.getByText("From Left")).toBeInTheDocument();
    expect(screen.queryByText("From Right")).not.toBeInTheDocument();
  });

  it("keeps the select-a-chat message when no chat viewport has a conversation", () => {
    renderViewport();

    expect(screen.getByTestId("empty-message")).toHaveTextContent(
      NO_CHAT_MESSAGE,
    );
  });

  it("scopes an artifact the AGENT created, tagged by the write path itself", () => {
    // The filter can only discriminate if the write side stamps a real id. It
    // used to read a chat-ui store field nothing ever wrote, so every agent
    // artifact landed untagged and this filter passed everything — hand-seeded
    // chatIds hid that. Drive the actual handler instead.
    seedLayout(layoutWithChat("chat-1"));
    act(() => {
      onArtifactEvent(noopGet, noopSet, {
        type: "artifact",
        artifact_id: "agent-1",
        title: "Agent Report",
        content: "body",
        response_id: "resp-1",
      } as never);
    });

    // Tagged with the open conversation...
    expect(useChatUIStore.getState().artifacts[0].chatId).toBe("chat-1");

    // ...so a pane bound to ANOTHER conversation must not show it.
    seedLayout(layoutWithChat("chat-2"));
    renderViewport();
    expect(screen.queryByText("Agent Report")).not.toBeInTheDocument();

    // ...and the pane bound to its own conversation does.
    cleanup();
    seedLayout(layoutWithChat("chat-1"));
    renderViewport();
    expect(screen.getByText("Agent Report")).toBeInTheDocument();
  });
});
