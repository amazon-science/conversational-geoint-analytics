import { create } from 'zustand';
import { SettingsState } from '@/lib/store/types';

// Hydration migration: agent ids naming an execution mode this release removed.
// A client still holding one would 404 every request with no UI to change it.
// Drop this once no client can still hold a removed id.
const REMOVED_AGENT_IDS = new Set(['seads']);

const loadPersistedSettings = () => {
  if (typeof window === 'undefined') {
    return {
      selectedModelId: null,
      selectedPersonaId: null,
      selectedPromptTemplateId: null,
      selectedAgentId: null,
    };
  }

  try {
    const storedModelId = localStorage.getItem('selectedModelId');
    const storedPersonaId = localStorage.getItem('selectedPersonaId');
    const storedPromptTemplateId = localStorage.getItem(
      'selectedPromptTemplateId',
    );
    const storedAgentId = localStorage.getItem('selectedAgentId');

    return {
      selectedModelId:
        storedModelId && storedModelId !== '' ? storedModelId : null,
      selectedPersonaId:
        storedPersonaId && storedPersonaId !== '' ? storedPersonaId : null,
      selectedPromptTemplateId: storedPromptTemplateId || null,
      selectedAgentId:
        storedAgentId && !REMOVED_AGENT_IDS.has(storedAgentId)
          ? storedAgentId
          : null,
    };
  } catch (error) {
    console.error('Failed to load persisted settings:', error);
    return {
      selectedModelId: null,
      selectedPersonaId: null,
      selectedPromptTemplateId: null,
      selectedAgentId: null,
    };
  }
};

const initialState = loadPersistedSettings();

export const useSettingsStore = create<SettingsState>((set, get) => ({
  selectedModelId: initialState.selectedModelId,
  selectedPersonaId: initialState.selectedPersonaId,
  selectedPromptTemplateId: initialState.selectedPromptTemplateId,
  selectedAgentId: initialState.selectedAgentId || 'chat',

  getEffectiveModelId: (defaultModelId?: string | null) => {
    const state = get();
    if (state.selectedModelId) {
      return state.selectedModelId;
    }
    return defaultModelId || null;
  },

  setSelectedModel: (modelId) => {
    // Never save empty string - treat as null
    const normalizedModelId = modelId && modelId !== '' ? modelId : null;

    set({ selectedModelId: normalizedModelId });

    if (typeof window !== 'undefined') {
      try {
        if (normalizedModelId) {
          localStorage.setItem('selectedModelId', normalizedModelId);
        } else {
          localStorage.removeItem('selectedModelId');
        }
      } catch (error) {
        console.error('Failed to persist selectedModelId:', error);
      }
    }
  },

  setSelectedPersona: (personaId) => {
    const normalizedPersonaId = personaId || null;

    console.log(
      `%c[PERSONAS DEBUG] Setting selectedPersonaId`,
      'background: #673ab7; color: white; padding: 2px 4px; border-radius: 2px;',
      {
        new: normalizedPersonaId,
        previous: get().selectedPersonaId,
        type: typeof normalizedPersonaId,
      },
    );

    console.log(
      `%c[PERSONAS STACK]`,
      'background: #3f51b5; color: white; padding: 2px 4px; border-radius: 2px;',
      new Error().stack,
    );

    set((state) => {
      const newState = { ...state, selectedPersonaId: normalizedPersonaId };
      console.log(
        '%c[PERSONAS STATE]',
        'background: #009688; color: white; padding: 2px 4px; border-radius: 2px;',
        {
          updated: true,
          newValue: newState.selectedPersonaId,
        },
      );
      return newState;
    });

    if (typeof window !== 'undefined') {
      try {
        if (normalizedPersonaId === null) {
          console.log('Removing selectedPersonaId from localStorage');
          localStorage.removeItem('selectedPersonaId');

          setTimeout(() => {
            const afterRemoval = localStorage.getItem('selectedPersonaId');
            console.log(
              '100ms after removal, localStorage value is:',
              afterRemoval === null ? 'null' : `"${afterRemoval}"`,
            );

            const currentState = get().selectedPersonaId;
            console.log('Current store state after removal:', currentState);
          }, 100);
        } else {
          localStorage.setItem('selectedPersonaId', normalizedPersonaId);
          console.log(
            'Stored in localStorage, value is now:',
            localStorage.getItem('selectedPersonaId'),
          );
        }
      } catch (error) {
        console.error('Failed to persist selectedPersonaId:', error);
      }
    }
  },

  setSelectedAgentId: (agentId) => {
    console.debug('Setting task handler:', agentId);
    set({ selectedAgentId: agentId });
    if (typeof window !== 'undefined') {
      try {
        localStorage.setItem('selectedAgentId', agentId);
        console.debug(
          'Persisted selectedAgentId to localStorage:',
          agentId,
          'Current localStorage value:',
          localStorage.getItem('selectedAgentId'),
        );
      } catch (error) {
        console.error('Failed to persist selectedAgentId:', error);
      }
    }
  },

  setSelectedPromptTemplate: (promptTemplateId) => {
    set({ selectedPromptTemplateId: promptTemplateId });
    if (typeof window !== 'undefined') {
      try {
        if (promptTemplateId) {
          localStorage.setItem('selectedPromptTemplateId', promptTemplateId);
        } else {
          localStorage.removeItem('selectedPromptTemplateId');
        }
      } catch (error) {
        console.error('Failed to persist selectedPromptTemplateId:', error);
      }
    }
  },

  // Atomic capture-and-clear operation for template ID
  captureAndClearTemplate: () => {
    const currentTemplateId = get().selectedPromptTemplateId;

    set({ selectedPromptTemplateId: null });
    if (typeof window !== 'undefined') {
      try {
        localStorage.removeItem('selectedPromptTemplateId');
      } catch (error) {
        console.error(
          'Failed to clear selectedPromptTemplateId from localStorage:',
          error,
        );
      }
    }

    return currentTemplateId;
  },

  fetchPrompts: async (_limit = 100, _lastEvaluatedKey, _category) => {
    return { prompt_templates: [], last_evaluated_key: null };
  },

  searchPrompts: async (_query, _limit = 100, _lastEvaluatedKey) => {
    return { prompt_templates: [], last_evaluated_key: null };
  },

  validateSelectedPersona: async () => {
    // Persona API removed - clear any persisted selection
    const state = get();
    if (state.selectedPersonaId) {
      get().setSelectedPersona(null);
    }
  },

  validateSelectedPromptTemplate: async () => {
    // Prompt template API removed - clear any persisted selection
    const state = get();
    if (state.selectedPromptTemplateId) {
      get().setSelectedPromptTemplate(null);
    }
  },
}));
