import { ChatSession, ListPromptTemplatesResponse } from '@/lib/types';
import { MessageState } from '@/lib/store/message/message-types';
import type { AccessibilitySettings } from '@/lib/accessibility/settings';

export interface ChatState {
  chats: ChatSession[];
  activeChat: ChatSession | null;
  activeChatId: string | null;
  isLoadingChats: boolean;

  fetchChats: (userId?: string) => Promise<void>;
  fetchChat: (chatId: string) => Promise<ChatSession | null>;
  createChat: (title: string, userId?: string) => Promise<ChatSession>;
  setActiveChat: (chatId: string | null, userId?: string) => Promise<void>;
  updateChatTitle: (chatId: string, title: string) => Promise<void>;
  deleteChat: (chatId: string) => Promise<void>;
}

export interface SettingsState {
  selectedModelId: string | null;
  selectedPersonaId: string | null;
  selectedPromptTemplateId: string | null;
  selectedAgentId: string; // Task handler name

  getEffectiveModelId: (defaultModelId?: string | null) => string | null;
  setSelectedModel: (modelId: string) => void;
  setSelectedPersona: (personaId: string | null) => void;
  setSelectedPromptTemplate: (promptTemplateId: string | null) => void;
  captureAndClearTemplate: () => string | null;
  fetchPrompts: (
    limit?: number,
    lastEvaluatedKey?: string,
    category?: string,
  ) => Promise<ListPromptTemplatesResponse>;
  searchPrompts: (
    query: string,
    limit?: number,
    lastEvaluatedKey?: string,
  ) => Promise<ListPromptTemplatesResponse>;
  setSelectedAgentId: (agentId: string) => void;
  validateSelectedPersona: () => Promise<void>;
  validateSelectedPromptTemplate: () => Promise<void>;
}

export type LayoutDensity = "spaced" | "compressed";

export interface UIState {
  isSidebarOpen: boolean;
  isSettingsOpen: boolean;
  activeModal: string | null;
  tooltips: Record<string, boolean>;
  theme: string;
  layoutDensity: LayoutDensity;
  accessibility: AccessibilitySettings;

  toggleSidebar: () => void;
  openSettings: () => void;
  closeSettings: () => void;
  openModal: (modalId: string) => void;
  closeModal: () => void;
  showTooltip: (tooltipId: string) => void;
  hideTooltip: (tooltipId: string) => void;
  setTheme: (theme: string) => void;
  setLayoutDensity: (density: LayoutDensity) => void;
  setAccessibility: (settings: AccessibilitySettings) => void;
}

export interface RootState
  extends Omit<
      SettingsState,
      | 'selectedModelId'
      | 'selectedPersonaId'
      | 'selectedPromptTemplateId'
      | 'selectedAgentId'
    >,
    Omit<
      UIState,
      'isSidebarOpen' | 'isSettingsOpen' | 'activeModal' | 'tooltips' | 'theme'
    >,
    MessageState {
  // Deprecated auth actions that remain for backward compatibility
  setCurrentUser: (userId: string) => void;
  setUserProfile: (profile: any | null) => void;
  login: () => Promise<void>;
  logout: () => Promise<void>;

  resetStore: () => void;

  // Auth state getters (deprecated - use useAuth() hook instead)
  readonly isAuthenticated: boolean;
  readonly currentUserId: string;
  readonly userProfile: {
    id: string;
    email: string;
    name: string;
    preferences: Record<string, any>;
  } | null;

  readonly chats: ChatSession[];
  readonly activeChat: ChatSession | null;
  readonly activeChatId: string | null;
  readonly isLoadingChats: boolean;

  readonly selectedModelId: string | null;
  readonly selectedPersonaId: string | null;
  readonly selectedPromptTemplateId: string | null;
  readonly selectedAgentId: string;

  readonly isSidebarOpen: boolean;
  readonly isSettingsOpen: boolean;
  readonly activeModal: string | null;
  readonly tooltips: Record<string, boolean>;
  readonly theme: string;
}

export interface StoreReferences {
  _authStore?: any; // Made optional as auth is now handled by useAuth() hook
  _settingsStore: any;
  _uiStore: any;
  _messageStore: any;
  _citationStore: any;
}
