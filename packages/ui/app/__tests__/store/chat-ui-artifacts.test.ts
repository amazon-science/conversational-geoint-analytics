/**
 * Tests for artifact state management in chat-ui-slice.
 *
 * Covers: addArtifact deduplication, updateArtifact, clearArtifacts,
 * activeArtifactId auto-selection, and the onArtifactEvent handler.
 */

import { useChatUIStore } from '@/lib/store/chat-ui-slice';

// Mock jose for auth-related imports
jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

// Mock notification service
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

// Mock citation store
jest.mock('@/lib/store/citation-slice', () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));

function makeArtifact(overrides = {}) {
  return {
    id: 'art-1',
    title: 'Test Report',
    content: '# Report',
    type: 'markdown',
    version: 1,
    persisted: false,
    ...overrides,
  };
}

describe('chat-ui-slice artifact state', () => {
  beforeEach(() => {
    // Reset store between tests
    useChatUIStore.setState({
      artifacts: [],
      activeArtifactId: null,
    });
  });

  describe('addArtifact', () => {
    it('adds a new artifact to the store', () => {
      const { addArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(1);
      expect(artifacts[0].id).toBe('art-1');
    });

    it('auto-selects first artifact as active', () => {
      const { addArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));

      const { activeArtifactId } = useChatUIStore.getState();
      expect(activeArtifactId).toBe('art-1');
    });

    it('does not change activeArtifactId when adding subsequent artifacts', () => {
      const { addArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      addArtifact(makeArtifact({ id: 'art-2', title: 'Second' }));

      const { activeArtifactId, artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(2);
      expect(activeArtifactId).toBe('art-1');
    });

    it('deduplicates by id — updates existing artifact', () => {
      const { addArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1', title: 'v1', content: 'old' }));
      addArtifact(makeArtifact({ id: 'art-1', title: 'v2', content: 'new' }));

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(1);
      expect(artifacts[0].title).toBe('v2');
      expect(artifacts[0].content).toBe('new');
    });

    it('does NOT deduplicate different IDs for same title', () => {
      const { addArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'toolu_01Abc', title: 'Report' }));
      addArtifact(
        makeArtifact({ id: '550e8400-uuid', title: 'Report', persisted: true }),
      );

      // Store correctly keeps both — dedup is by ID, not title.
      // The dual-emission fix is upstream (single emission from worker).
      const { artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(2);
    });
  });

  describe('upsertArtifactStub', () => {
    it('adds a new stub when the artifact is unknown', () => {
      const { upsertArtifactStub } = useChatUIStore.getState();
      upsertArtifactStub(
        makeArtifact({ id: 'art-1', content: '', persisted: true }),
      );

      const { artifacts, activeArtifactId } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(1);
      expect(activeArtifactId).toBe('art-1');
    });

    it('does not clobber loaded content with an empty stub', () => {
      const { addArtifact, upsertArtifactStub, updateArtifact } =
        useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1', content: '', persisted: true }));
      updateArtifact('art-1', { content: '# Loaded body' });

      // A replayed/hydration stub arrives after content was lazy-loaded.
      upsertArtifactStub(
        makeArtifact({ id: 'art-1', content: '', persisted: true, title: 'Newer' }),
      );

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(1);
      expect(artifacts[0].content).toBe('# Loaded body');
      expect(artifacts[0].title).toBe('Newer');
    });

    it('does not clobber a known language with undefined', () => {
      const { addArtifact, upsertArtifactStub } = useChatUIStore.getState();
      addArtifact(
        makeArtifact({ id: 'art-1', language: 'python', persisted: true }),
      );
      upsertArtifactStub(makeArtifact({ id: 'art-1', persisted: true }));

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts[0].language).toBe('python');
    });

    it('does not steal the active selection on re-upsert', () => {
      const { addArtifact, upsertArtifactStub, setActiveArtifactId } =
        useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      addArtifact(makeArtifact({ id: 'art-2' }));
      setActiveArtifactId('art-2');

      upsertArtifactStub(makeArtifact({ id: 'art-1', persisted: true }));

      expect(useChatUIStore.getState().activeArtifactId).toBe('art-2');
    });
  });

  describe('updateArtifact', () => {
    it('updates content for a persisted artifact', () => {
      const { addArtifact, updateArtifact } = useChatUIStore.getState();
      addArtifact(
        makeArtifact({ id: 'art-1', content: '', persisted: true }),
      );
      updateArtifact('art-1', { content: '# Loaded from S3' });

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts[0].content).toBe('# Loaded from S3');
    });

    it('does nothing for non-existent artifact', () => {
      const { addArtifact, updateArtifact } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      updateArtifact('art-nonexistent', { content: 'nothing' });

      const { artifacts } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(1);
      expect(artifacts[0].content).toBe('# Report');
    });
  });

  describe('document artifacts (type and mimeType travel together)', () => {
    const doc = (overrides = {}) =>
      makeArtifact({
        id: 'doc-1',
        title: 'Q3.pdf',
        content: '',
        type: 'document',
        mimeType: 'application/pdf',
        persisted: true,
        ...overrides,
      });
    const only = () => useChatUIStore.getState().artifacts[0];

    it('keeps the mimeType of a document when a stub refreshes it', () => {
      useChatUIStore.getState().addArtifact(doc({ mimeType: 'image/png' }));

      useChatUIStore.getState().upsertArtifactStub(
        doc({ title: 'Renamed.png', mimeType: 'image/png' }) as never,
      );

      expect(only()).toMatchObject({
        title: 'Renamed.png',
        type: 'document',
        mimeType: 'image/png',
      });
    });

    it('clears a stale mimeType when a stub turns a document into text', () => {
      useChatUIStore.getState().addArtifact(doc());

      useChatUIStore.getState().upsertArtifactStub(
        makeArtifact({ id: 'doc-1', type: 'html', mimeType: undefined }) as never,
      );

      expect(only().type).toBe('html');
      expect(only().mimeType).toBeUndefined();
    });

    it('replaces the whole kind when addArtifact re-adds the same id as text', () => {
      useChatUIStore.getState().addArtifact(doc());

      useChatUIStore.getState().addArtifact(
        makeArtifact({ id: 'doc-1', type: 'markdown' }) as never,
      );

      expect(only().type).toBe('markdown');
      expect(only().mimeType).toBeUndefined();
    });

    it('lets an in-place update change content and title but never the kind', () => {
      useChatUIStore.getState().addArtifact(doc());

      useChatUIStore.getState().updateArtifact('doc-1', { title: 'New title' });

      expect(only()).toMatchObject({
        title: 'New title',
        type: 'document',
        mimeType: 'application/pdf',
      });
    });
  });

  describe('clearArtifacts', () => {
    it('removes all artifacts and resets active', () => {
      const { addArtifact, clearArtifacts } = useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      addArtifact(makeArtifact({ id: 'art-2' }));
      clearArtifacts();

      const { artifacts, activeArtifactId } = useChatUIStore.getState();
      expect(artifacts).toHaveLength(0);
      expect(activeArtifactId).toBeNull();
    });
  });

  describe('setActiveArtifactId', () => {
    it('selects an artifact by ID', () => {
      const { addArtifact, setActiveArtifactId } =
        useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      addArtifact(makeArtifact({ id: 'art-2' }));
      setActiveArtifactId('art-2');

      const { activeArtifactId } = useChatUIStore.getState();
      expect(activeArtifactId).toBe('art-2');
    });

    it('can be set to null', () => {
      const { addArtifact, setActiveArtifactId } =
        useChatUIStore.getState();
      addArtifact(makeArtifact({ id: 'art-1' }));
      setActiveArtifactId(null);

      const { activeArtifactId } = useChatUIStore.getState();
      expect(activeArtifactId).toBeNull();
    });
  });
});

describe('UpdateArtifact flow', () => {
  beforeEach(() => {
    useChatUIStore.setState({ artifacts: [], activeArtifactId: null });
  });

  it('update event with same ID merges into existing artifact', () => {
    const { addArtifact } = useChatUIStore.getState();

    // SaveArtifact event arrives
    addArtifact({
      id: 'art-uuid-001',
      title: 'Report v1',
      content: '',
      type: 'markdown',
      version: 1,
      persisted: true,
      chatId: 'chat-1',
      messageId: 'resp-1',
    });

    // Simulate content loaded from Xylem
    useChatUIStore.getState().updateArtifact('art-uuid-001', {
      content: '# Original content',
    });

    // UpdateArtifact event arrives with same ID — clears content for re-fetch
    addArtifact({
      id: 'art-uuid-001',
      title: 'Report v2',
      content: '',
      type: 'markdown',
      version: 1,
      persisted: true,
      chatId: 'chat-1',
      messageId: 'resp-1',
    });

    const { artifacts } = useChatUIStore.getState();
    // Dedup keeps single artifact
    expect(artifacts).toHaveLength(1);
    // Title updated
    expect(artifacts[0].title).toBe('Report v2');
    // Content cleared — viewport will re-fetch from Xylem
    expect(artifacts[0].content).toBe('');
    expect(artifacts[0].persisted).toBe(true);
  });

  it('only one artifact exists after create + update cycle', () => {
    const { addArtifact } = useChatUIStore.getState();

    addArtifact(makeArtifact({ id: 'art-1', title: 'v1', persisted: true, content: '' }));
    addArtifact(makeArtifact({ id: 'art-1', title: 'v2', persisted: true, content: '' }));
    addArtifact(makeArtifact({ id: 'art-1', title: 'v3', persisted: true, content: '' }));

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts).toHaveLength(1);
    expect(artifacts[0].title).toBe('v3');
  });
});

describe('Artifact scoping across chats', () => {
  // The store keeps every artifact regardless of conversation; scoping is a
  // read-time filter in the viewport against the OPEN chat (open-chat.ts).
  const OPEN_CHAT = 'chat-1';

  beforeEach(() => {
    useChatUIStore.setState({ artifacts: [], activeArtifactId: null });
  });

  it('keeps artifacts from every conversation, never clearing on a switch', () => {
    const { addArtifact } = useChatUIStore.getState();

    addArtifact(
      makeArtifact({ id: 'art-1', chatId: 'chat-1', title: 'Chat 1 Report' }),
    );
    addArtifact(
      makeArtifact({ id: 'art-2', chatId: 'chat-2', title: 'Chat 2 Report' }),
    );

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts.map((a) => a.id)).toEqual(['art-1', 'art-2']);
  });

  it('artifacts without chatId are visible in any chat', () => {
    const { addArtifact } = useChatUIStore.getState();

    // Artifact loaded from workspace persistence (no chatId)
    addArtifact(makeArtifact({ id: 'art-global', title: 'Global Report' }));

    // Artifact from current chat
    addArtifact(
      makeArtifact({ id: 'art-chat', chatId: 'chat-1', title: 'Chat Report' }),
    );

    const { artifacts } = useChatUIStore.getState();
    expect(artifacts).toHaveLength(2);
  });

  it('chatId-scoped filtering works correctly', () => {
    const { addArtifact } = useChatUIStore.getState();

    addArtifact(
      makeArtifact({ id: 'art-c1', chatId: 'chat-1', title: 'Report A' }),
    );
    addArtifact(
      makeArtifact({ id: 'art-c2', chatId: 'chat-2', title: 'Report B' }),
    );
    addArtifact(
      makeArtifact({ id: 'art-global', title: 'Global' }), // no chatId
    );

    const { artifacts } = useChatUIStore.getState();

    // Full store has all three
    expect(artifacts).toHaveLength(3);

    // Filtering logic (mirrors what viewport components do):
    const filtered = artifacts.filter(
      (a) => !a.chatId || a.chatId === OPEN_CHAT,
    );
    expect(filtered).toHaveLength(2);
    expect(filtered.map((a) => a.id).sort()).toEqual(['art-c1', 'art-global']);
  });
});
