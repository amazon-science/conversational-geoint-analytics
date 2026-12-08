/**
 * Which conversation is open — resolved from the layout, not stored twice.
 *
 * A chat viewport (floating or in the layout) keeps its chatId in its OWN
 * viewport state, so the viewport store is the only thing that knows whether a
 * chat is open at all. Everything that needs to tag or filter by the open
 * conversation reads it here, so the artifacts pane and the event handlers that
 * stamp artifacts can never disagree.
 */

import {
  useViewportStore,
  type FloatingViewportState,
} from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

/** An unsent conversation: a chat is open, but has no id to tag or filter by. */
export const UNSENT_CHAT_ID = "new";

/** The conversation this node holds, or null when it is not a chat with one. */
function nodeChatId(node: LayoutNode): string | null {
  if (node.type !== "viewport" || node.viewport !== "chat") return null;
  const chatId = node.state?.chatId;
  return typeof chatId === "string" && chatId ? chatId : null;
}

/** Every chat viewport that has a conversation open, in layout order. */
function collectChatNodes(
  node: LayoutNode,
  out: LayoutNode[] = [],
): LayoutNode[] {
  if (node.type === "split") {
    collectChatNodes(node.children[0], out);
    collectChatNodes(node.children[1], out);
  } else if (nodeChatId(node)) {
    out.push(node);
  }
  return out;
}

/**
 * The conversation a chat surface has open — a popped-out chat wins.
 *
 * Among layout panes the rule is `resolveTargetMapId`'s: the ACTIVE pane, else
 * the first in layout order. Taking layout order alone made two chats side by
 * side tag the right-hand pane's artifacts with the LEFT pane's conversation,
 * which then vanished when the left chat switched. A popped-out chat wins
 * outright: it is the top-most surface and sets no activeViewportId to compare.
 */
export function resolveOpenChatId(state: {
  layout: LayoutNode;
  activeViewportId?: string | null;
  floatingViewport: FloatingViewportState | null;
}): string | null {
  const floating =
    state.floatingViewport?.type === "chat"
      ? state.floatingViewport.state?.chatId
      : undefined;
  if (typeof floating === "string" && floating) return floating;

  const chats = collectChatNodes(state.layout);
  if (chats.length === 0) return null;
  if (state.activeViewportId) {
    const active = chats.find((n) => n.id === state.activeViewportId);
    if (active) return nodeChatId(active);
  }
  return nodeChatId(chats[0]);
}

/**
 * The open conversation's id, or null when there is none yet to name — the
 * value to tag an artifact with, and to filter tagged artifacts by.
 */
export function openChatId(): string | null {
  const id = resolveOpenChatId(useViewportStore.getState());
  return id === UNSENT_CHAT_ID ? null : id;
}
