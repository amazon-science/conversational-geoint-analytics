/**
 * Tests for clearChatState in chat-ui-slice (#167).
 *
 * Verifies that clearChatState resets activeArtifactId and artifacts — used
 * during workspace transitions. Which conversation is open is not stored here;
 * it lives in the chat viewport's layout state (lib/store/open-chat.ts).
 */

import { useChatUIStore } from '@/lib/store/chat-ui-slice';

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));

describe('chat-ui-slice clearChatState', () => {
  beforeEach(() => {
    useChatUIStore.setState({
      activeArtifactId: 'art-456',
      artifacts: [
        {
          id: 'art-456',
          title: 'Report',
          content: '# Test',
          type: 'markdown',
          version: 1,
          persisted: false,
        },
      ],
    });
  });

  it('clears activeArtifactId', () => {
    useChatUIStore.getState().clearChatState();
    expect(useChatUIStore.getState().activeArtifactId).toBeNull();
  });

  it('clears artifacts array', () => {
    useChatUIStore.getState().clearChatState();
    expect(useChatUIStore.getState().artifacts).toHaveLength(0);
  });

  it('does not affect floatingChatOpen state', () => {
    useChatUIStore.setState({ floatingChatOpen: true });
    useChatUIStore.getState().clearChatState();
    expect(useChatUIStore.getState().floatingChatOpen).toBe(true);
  });
});
