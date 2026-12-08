jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));
jest.mock('@/lib/store/workspace-slice', () => ({
  useWorkspaceStore: {
    getState: () => ({ activeWorkspaceId: null }),
  },
}));

import { isChatInFocus } from '@/lib/store/message/message-handlers';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useViewportStore } from '@/lib/store/viewport-slice';

/**
 * Contract of isChatInFocus(responseId):
 *
 * A chat is "in focus" when a chat viewport currently SHOWING that chat
 * exists in the workspace layout (or as the floating viewport). The old
 * implementation returned true on every path, so unfocused-chat
 * notifications (response-completed toast, app-level routing) could never
 * fire. Rules:
 *  - chat viewport in the layout with state.chatId === the message's chat
 *    → focused.
 *  - chat viewport showing a DIFFERENT chat (or no chat selected — list
 *    view) → NOT focused.
 *  - no chat viewport anywhere → NOT focused.
 *  - floating chat viewport showing the chat → focused.
 *  - unknown message / missing chat_id → focused (conservative: never
 *    spam toasts on indeterminate state).
 */

const RESP = 'resp-focus-1';
const CHAT = 'chat-focus-1';

function seedMessage(chatId: string | null = CHAT) {
  useMessageStore.setState({
    messages: {
      [RESP]: {
        message_id: RESP,
        chat_id: chatId,
        kind: 'response',
        parts: [],
        timestamp: new Date().toISOString(),
        status: 'streaming',
      } as never,
    },
  });
}

function setLayout(layout: unknown, floating: unknown = null) {
  useViewportStore.setState({
    layout: layout as never,
    floatingViewport: floating as never,
  });
}

afterEach(() => {
  useMessageStore.setState({ messages: {} });
  setLayout({ type: 'viewport', id: 'default', viewport: 'chat' });
});

describe('isChatInFocus', () => {
  it('is focused when a chat viewport shows this chat', () => {
    seedMessage();
    setLayout({
      type: 'viewport',
      id: 'v1',
      viewport: 'chat',
      state: { chatId: CHAT },
    });
    expect(isChatInFocus(RESP)).toBe(true);
  });

  it('is NOT focused when the chat viewport shows a different chat', () => {
    seedMessage();
    setLayout({
      type: 'viewport',
      id: 'v1',
      viewport: 'chat',
      state: { chatId: 'chat-other' },
    });
    expect(isChatInFocus(RESP)).toBe(false);
  });

  it('is NOT focused when the chat viewport is on the list view (no chatId)', () => {
    seedMessage();
    setLayout({ type: 'viewport', id: 'v1', viewport: 'chat' });
    expect(isChatInFocus(RESP)).toBe(false);
  });

  it('is NOT focused when no chat viewport exists in the layout', () => {
    seedMessage();
    setLayout({ type: 'viewport', id: 'v1', viewport: 'map' });
    expect(isChatInFocus(RESP)).toBe(false);
  });

  it('finds the chat viewport nested inside splits', () => {
    seedMessage();
    setLayout({
      type: 'split',
      id: 's1',
      direction: 'horizontal',
      ratio: 0.5,
      children: [
        { type: 'viewport', id: 'v1', viewport: 'map' },
        {
          type: 'split',
          id: 's2',
          direction: 'vertical',
          ratio: 0.5,
          children: [
            { type: 'viewport', id: 'v2', viewport: 'explorer' },
            { type: 'viewport', id: 'v3', viewport: 'chat', state: { chatId: CHAT } },
          ],
        },
      ],
    });
    expect(isChatInFocus(RESP)).toBe(true);
  });

  it('counts a floating chat viewport showing the chat as focused', () => {
    seedMessage();
    setLayout(
      { type: 'viewport', id: 'v1', viewport: 'map' },
      { type: 'chat', state: { chatId: CHAT } },
    );
    expect(isChatInFocus(RESP)).toBe(true);
  });

  it('defaults to focused for an unknown message', () => {
    setLayout({ type: 'viewport', id: 'v1', viewport: 'map' });
    expect(isChatInFocus('resp-unknown')).toBe(true);
  });

  it('defaults to focused when the message has no chat_id', () => {
    seedMessage(null);
    setLayout({ type: 'viewport', id: 'v1', viewport: 'map' });
    expect(isChatInFocus(RESP)).toBe(true);
  });
});
