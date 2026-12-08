/**
 * CONTRACT (lib/store/settings-slice.ts — useSettingsStore):
 *
 * Initialization:
 * - On module load, hydrates selectedModelId / selectedPersonaId /
 *   selectedPromptTemplateId / selectedAgentId from localStorage.
 * - Empty-string stored values for modelId/personaId are treated as null.
 * - Missing selectedAgentId defaults to 'chat'; a stored id naming an
 *   execution mode the platform removed is discarded and also defaults, while
 *   any other stored id (a custom agent) hydrates untouched.
 * - If localStorage access throws, all persisted values fall back to null
 *   (agentId then defaults to 'chat').
 *
 * getEffectiveModelId(defaultModelId?):
 * - Returns selectedModelId when set; otherwise defaultModelId; otherwise null.
 *
 * setSelectedModel(modelId):
 * - Normalizes '' / falsy to null in state.
 * - Persists non-null values to localStorage('selectedModelId'); removes the
 *   key when null. Persistence errors are swallowed (state still updates).
 *
 * setSelectedPersona(personaId):
 * - Normalizes falsy to null in state.
 * - Persists non-null values to localStorage('selectedPersonaId'); removes
 *   the key when null. Persistence errors are swallowed.
 *
 * setSelectedAgentId(agentId):
 * - Sets state and persists to localStorage('selectedAgentId'). Persistence
 *   errors are swallowed.
 *
 * setSelectedPromptTemplate(id):
 * - Sets state; persists truthy values, removes the key for null.
 *
 * captureAndClearTemplate():
 * - Returns the current selectedPromptTemplateId, clears it in state, and
 *   removes it from localStorage (errors swallowed, still returns value).
 *
 * fetchPrompts / searchPrompts (stripped stubs):
 * - Resolve to { prompt_templates: [], last_evaluated_key: null }.
 *
 * validateSelectedPersona / validateSelectedPromptTemplate (stripped):
 * - Clear any persisted selection (state -> null, localStorage key removed);
 *   no-op when nothing is selected.
 */

import type { SettingsState } from '@/lib/store/types';
import type { UseBoundStore, StoreApi } from 'zustand';

type SettingsStore = UseBoundStore<StoreApi<SettingsState>>;

// The slice reads localStorage at module-load time, so each test loads a
// fresh copy of the module via jest.isolateModules after seeding storage.
const loadStore = (): SettingsStore => {
  let store: SettingsStore;
  jest.isolateModules(() => {

    store = require('@/lib/store/settings-slice').useSettingsStore;
  });
  return store!;
};

beforeEach(() => {
  localStorage.clear();
  jest.restoreAllMocks();
  // Silence the slice's verbose debug logging.
  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'debug').mockImplementation(() => {});
  jest.spyOn(console, 'error').mockImplementation(() => {});
});

describe('initialization from localStorage', () => {
  it('defaults to nulls and agentId "chat" when storage is empty', () => {
    const store = loadStore();
    const state = store.getState();
    expect(state.selectedModelId).toBeNull();
    expect(state.selectedPersonaId).toBeNull();
    expect(state.selectedPromptTemplateId).toBeNull();
    expect(state.selectedAgentId).toBe('chat');
  });

  it('hydrates persisted values', () => {
    localStorage.setItem('selectedModelId', 'model-1');
    localStorage.setItem('selectedPersonaId', 'persona-1');
    localStorage.setItem('selectedPromptTemplateId', 'tpl-1');
    localStorage.setItem('selectedAgentId', 'cedar');

    const state = loadStore().getState();
    expect(state.selectedModelId).toBe('model-1');
    expect(state.selectedPersonaId).toBe('persona-1');
    expect(state.selectedPromptTemplateId).toBe('tpl-1');
    expect(state.selectedAgentId).toBe('cedar');
  });

  it('discards a persisted agent id for a removed execution mode', () => {
    // Nothing serves 'seads' any more, and no UI can clear it — a client
    // holding it would 404 every message it sent.
    localStorage.setItem('selectedAgentId', 'seads');

    expect(loadStore().getState().selectedAgentId).toBe('chat');
  });

  it('keeps a persisted custom agent id', () => {
    localStorage.setItem('selectedAgentId', 'my-agent');

    expect(loadStore().getState().selectedAgentId).toBe('my-agent');
  });

  it('treats empty-string modelId and personaId as null', () => {
    localStorage.setItem('selectedModelId', '');
    localStorage.setItem('selectedPersonaId', '');

    const state = loadStore().getState();
    expect(state.selectedModelId).toBeNull();
    expect(state.selectedPersonaId).toBeNull();
  });

  it('falls back to defaults when localStorage.getItem throws', () => {
    jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });

    const state = loadStore().getState();
    expect(state.selectedModelId).toBeNull();
    expect(state.selectedPersonaId).toBeNull();
    expect(state.selectedPromptTemplateId).toBeNull();
    expect(state.selectedAgentId).toBe('chat');
  });
});

describe('getEffectiveModelId', () => {
  it('prefers the explicitly selected model', () => {
    const store = loadStore();
    store.getState().setSelectedModel('model-x');
    expect(store.getState().getEffectiveModelId('default-model')).toBe(
      'model-x',
    );
  });

  it('falls back to the provided default when nothing is selected', () => {
    const store = loadStore();
    expect(store.getState().getEffectiveModelId('default-model')).toBe(
      'default-model',
    );
  });

  it('returns null when neither a selection nor a default exists', () => {
    const store = loadStore();
    expect(store.getState().getEffectiveModelId()).toBeNull();
    expect(store.getState().getEffectiveModelId(null)).toBeNull();
  });
});

describe('setSelectedModel', () => {
  it('sets state and persists to localStorage', () => {
    const store = loadStore();
    store.getState().setSelectedModel('model-2');
    expect(store.getState().selectedModelId).toBe('model-2');
    expect(localStorage.getItem('selectedModelId')).toBe('model-2');
  });

  it('normalizes empty string to null and removes the persisted key', () => {
    const store = loadStore();
    store.getState().setSelectedModel('model-2');
    store.getState().setSelectedModel('');
    expect(store.getState().selectedModelId).toBeNull();
    expect(localStorage.getItem('selectedModelId')).toBeNull();
  });

  it('removes the persisted key when set to null', () => {
    const store = loadStore();
    store.getState().setSelectedModel('model-2');
    store.getState().setSelectedModel(null);
    expect(store.getState().selectedModelId).toBeNull();
    expect(localStorage.getItem('selectedModelId')).toBeNull();
  });

  it('still updates state when persistence throws', () => {
    const store = loadStore();
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    expect(() => store.getState().setSelectedModel('model-3')).not.toThrow();
    expect(store.getState().selectedModelId).toBe('model-3');
  });
});

describe('setSelectedPersona', () => {
  it('sets state and persists to localStorage', () => {
    const store = loadStore();
    store.getState().setSelectedPersona('persona-2');
    expect(store.getState().selectedPersonaId).toBe('persona-2');
    expect(localStorage.getItem('selectedPersonaId')).toBe('persona-2');
  });

  it('normalizes falsy values to null and removes the persisted key', () => {
    jest.useFakeTimers();
    try {
      const store = loadStore();
      store.getState().setSelectedPersona('persona-2');
      store.getState().setSelectedPersona('');
      expect(store.getState().selectedPersonaId).toBeNull();
      expect(localStorage.getItem('selectedPersonaId')).toBeNull();
      // Flush the debug setTimeout scheduled on removal.
      jest.runAllTimers();
      expect(store.getState().selectedPersonaId).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });

  it('still updates state when persistence throws', () => {
    const store = loadStore();
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    expect(() => store.getState().setSelectedPersona('p')).not.toThrow();
    expect(store.getState().selectedPersonaId).toBe('p');
  });
});

describe('setSelectedAgentId', () => {
  it('sets state and persists to localStorage', () => {
    const store = loadStore();
    store.getState().setSelectedAgentId('cedar');
    expect(store.getState().selectedAgentId).toBe('cedar');
    expect(localStorage.getItem('selectedAgentId')).toBe('cedar');
  });

  it('still updates state when persistence throws', () => {
    const store = loadStore();
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    expect(() => store.getState().setSelectedAgentId('cedar')).not.toThrow();
    expect(store.getState().selectedAgentId).toBe('cedar');
  });
});

describe('setSelectedPromptTemplate', () => {
  it('sets state and persists to localStorage', () => {
    const store = loadStore();
    store.getState().setSelectedPromptTemplate('tpl-2');
    expect(store.getState().selectedPromptTemplateId).toBe('tpl-2');
    expect(localStorage.getItem('selectedPromptTemplateId')).toBe('tpl-2');
  });

  it('clears state and removes the persisted key when set to null', () => {
    const store = loadStore();
    store.getState().setSelectedPromptTemplate('tpl-2');
    store.getState().setSelectedPromptTemplate(null);
    expect(store.getState().selectedPromptTemplateId).toBeNull();
    expect(localStorage.getItem('selectedPromptTemplateId')).toBeNull();
  });

  it('still updates state when persistence throws', () => {
    const store = loadStore();
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    expect(() =>
      store.getState().setSelectedPromptTemplate('tpl-3'),
    ).not.toThrow();
    expect(store.getState().selectedPromptTemplateId).toBe('tpl-3');
  });
});

describe('captureAndClearTemplate', () => {
  it('returns the current template id and clears it everywhere', () => {
    const store = loadStore();
    store.getState().setSelectedPromptTemplate('tpl-9');

    const captured = store.getState().captureAndClearTemplate();

    expect(captured).toBe('tpl-9');
    expect(store.getState().selectedPromptTemplateId).toBeNull();
    expect(localStorage.getItem('selectedPromptTemplateId')).toBeNull();
  });

  it('returns null when no template is selected', () => {
    const store = loadStore();
    expect(store.getState().captureAndClearTemplate()).toBeNull();
  });

  it('still returns the captured id and clears state when removal throws', () => {
    const store = loadStore();
    store.getState().setSelectedPromptTemplate('tpl-9');
    jest.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });

    expect(store.getState().captureAndClearTemplate()).toBe('tpl-9');
    expect(store.getState().selectedPromptTemplateId).toBeNull();
  });
});

describe('stripped prompt APIs', () => {
  it('fetchPrompts resolves to an empty result set', async () => {
    const store = loadStore();
    await expect(store.getState().fetchPrompts()).resolves.toEqual({
      prompt_templates: [],
      last_evaluated_key: null,
    });
  });

  it('searchPrompts resolves to an empty result set', async () => {
    const store = loadStore();
    await expect(store.getState().searchPrompts('anything')).resolves.toEqual({
      prompt_templates: [],
      last_evaluated_key: null,
    });
  });
});

describe('validateSelectedPersona', () => {
  it('clears a persisted persona selection', async () => {
    localStorage.setItem('selectedPersonaId', 'persona-old');
    const store = loadStore();
    expect(store.getState().selectedPersonaId).toBe('persona-old');

    await store.getState().validateSelectedPersona();

    expect(store.getState().selectedPersonaId).toBeNull();
    expect(localStorage.getItem('selectedPersonaId')).toBeNull();
  });

  it('is a no-op when nothing is selected', async () => {
    const store = loadStore();
    const removeSpy = jest.spyOn(Storage.prototype, 'removeItem');

    await store.getState().validateSelectedPersona();

    expect(store.getState().selectedPersonaId).toBeNull();
    expect(removeSpy).not.toHaveBeenCalledWith('selectedPersonaId');
  });
});

describe('validateSelectedPromptTemplate', () => {
  it('clears a persisted prompt template selection', async () => {
    localStorage.setItem('selectedPromptTemplateId', 'tpl-old');
    const store = loadStore();
    expect(store.getState().selectedPromptTemplateId).toBe('tpl-old');

    await store.getState().validateSelectedPromptTemplate();

    expect(store.getState().selectedPromptTemplateId).toBeNull();
    expect(localStorage.getItem('selectedPromptTemplateId')).toBeNull();
  });

  it('is a no-op when nothing is selected', async () => {
    const store = loadStore();
    const removeSpy = jest.spyOn(Storage.prototype, 'removeItem');

    await store.getState().validateSelectedPromptTemplate();

    expect(store.getState().selectedPromptTemplateId).toBeNull();
    expect(removeSpy).not.toHaveBeenCalledWith('selectedPromptTemplateId');
  });
});
