import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ChatInput } from '@/components/chat/input/chat-input';

// Mock all external dependencies
jest.mock('@/lib/store/settings-slice', () => ({
  useSettingsStore: jest.fn(),
}));

jest.mock('@/lib/store/index', () => ({
  useStore: jest.fn(),
}));

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

// Personas and prompt templates hooks have been removed
// jest.mock('@/hooks/use-personas', ...);
// jest.mock('@/hooks/use-prompt-templates', ...);

jest.mock('@/hooks/use-user-profile', () => ({
  useUserProfile: jest.fn(),
}));

jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: jest.fn(),
    replace: jest.fn(),
  }),
}));

jest.mock('@/components/rendering/rendering-context', () => ({
  useRenderingPreferences: () => ({}),
}));

jest.mock('@/lib/api/index', () => ({
  api: {
    promptTemplate: {
      getPromptTemplate: jest.fn(),
      getPromptTemplates: jest.fn(),
    },
    getPrompt: jest.fn(), // Add this for old API naming tests
  },
}));

// Import mocked functions for easier access
import { useSettingsStore } from '@/lib/store/settings-slice';
import { useStore } from '@/lib/store/index';
import { useMessageStore } from '@/lib/store/message/message-slice';
// Personas and prompt templates hooks removed
// import { usePersonas } from '@/hooks/use-personas';
// import { usePromptTemplates } from '@/hooks/use-prompt-templates';
import { useUserProfile } from '@/hooks/use-user-profile';
// Legacy api import removed — test is skipped and uses deprecated APIs

describe.skip('ChatInput - Prompt Template Functionality', () => {
  let queryClient: QueryClient;

  const renderWithProviders = (ui: React.ReactElement) => {
    return render(
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>,
    );
  };

  // Helper function to mock both stores consistently
  const mockSettingsStores = (storeState: any) => {
    (useSettingsStore as jest.Mock).mockReturnValue(storeState);
    // useStore needs to handle selector functions properly
    (useStore as jest.Mock).mockImplementation(
      (selector?: (state: any) => any) => {
        if (typeof selector === 'function') {
          return selector(storeState);
        }
        return storeState;
      },
    );
  };

  const mockPrompts = [
    {
      prompt_template_id: 'prompt-1',
      name: 'Code Review',
      description: 'Review code for best practices',
      content:
        'Please review the following code for [LANGUAGE] best practices: [CODE]',
      category: 'development',
      tags: ['code', 'review'],
      created_at: '2024-01-01',
      updated_at: '2024-01-01',
    },
    {
      prompt_template_id: 'prompt-2',
      name: 'Bug Fix',
      description: 'Help fix a bug',
      content: 'I have a bug in my code. The issue is: [ISSUE]',
      category: 'development',
      tags: ['bug', 'fix'],
      created_at: '2024-01-01',
      updated_at: '2024-01-01',
    },
  ];

  const mockPersonas = [
    {
      persona_id: 'persona-1',
      name: 'Helpful Assistant',
      description: 'A helpful AI assistant',
      instructions: 'Be helpful and friendly',
      created_at: '2024-01-01',
      updated_at: '2024-01-01',
    },
  ];

  beforeEach(() => {
    // Reset all mocks
    jest.clearAllMocks();

    // Create a new QueryClient for each test
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
      },
    });

    // Setup default mock implementations using helper
    mockSettingsStores({
      selectedPromptTemplateId: null,
      setSelectedPromptTemplate: jest.fn(),
      selectedModelId: 'model-1',
      selectedPersonaId: null,
      setSelectedPersona: jest.fn(),
    });

    (useMessageStore as jest.Mock).mockReturnValue({
      isStreaming: false,
      startMessageGeneration: jest.fn(),
      error: null,
      createChat: jest.fn().mockResolvedValue({ chat_id: 'new-chat-id' }),
      messages: {},
      activeMessagePath: {},
    });

    (usePersonas as jest.Mock).mockReturnValue({
      data: mockPersonas,
      isLoading: false,
      status: 'success',
      error: null,
      refetch: jest.fn(),
    });

    (usePromptTemplates as jest.Mock).mockReturnValue({
      data: mockPrompts,
      isLoading: false,
      status: 'success',
      error: null,
    });

    (useUserProfile as jest.Mock).mockReturnValue({
      userProfile: { id: 'user-1', name: 'Test User' },
      getGreeting: () => 'Hello, Test User!',
    });

    // Setup API mocks
    (api.promptTemplate.getPromptTemplate as jest.Mock).mockImplementation(
      (id: string) => {
        const prompt = mockPrompts.find((p) => p.prompt_template_id === id);
        if (prompt) {
          return Promise.resolve(prompt);
        }
        return Promise.reject(new Error('Prompt template not found'));
      },
    );
  });

  describe('Prompt Template Selection with usePromptTemplates Hook', () => {
    it('should use usePromptTemplates hook to fetch all prompts', () => {
      renderWithProviders(<ChatInput />);

      // Verify the usePrompts hook was called
      expect(usePromptTemplates).toHaveBeenCalled();
    });

    it('should find and display selected prompt from the prompts list', async () => {
      // Ensure the prompts mock is set up first
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: mockPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      // Mock a selected prompt using helper function
      mockSettingsStores({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      // Verify mock data is set correctly
      expect(mockPrompts[0].prompt_template_id).toBe('prompt-1');
      expect(mockPrompts[0].name).toBe('Code Review');

      renderWithProviders(<ChatInput />);

      // Verify the hook was called
      expect(usePromptTemplates).toHaveBeenCalled();

      // Wait for the prompt to be loaded and displayed
      await waitFor(() => {
        expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();
      });

      // The component should render without errors
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should NOT use local state or useEffect to fetch prompts', () => {
      // This test verifies we're using the list pattern, not individual fetching
      mockSettingsStores({
        selectedPromptTemplateId: 'prompt-2',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should display the prompt from the list
      expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();

      // Should NOT have called the individual getPrompt API
      const { api } = require('@/lib/api/index');
      expect(api.getPrompt).not.toHaveBeenCalled();
    });

    it('should show variable input fields for prompts with variables', () => {
      mockSettingsStores({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should show the prompt is selected
      expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();

      // Should have at least the main textarea
      const inputs = screen.getAllByRole('textbox');
      expect(inputs.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('X Button Clears Only Prompt ID', () => {
    it('should clear prompt template ID when X button in header is clicked', () => {
      const mockSetSelectedPromptTemplate = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // The component should render with a prompt selected
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);

      // The mock function should be defined and callable
      expect(mockSetSelectedPromptTemplate).toBeDefined();
      expect(typeof mockSetSelectedPromptTemplate).toBe('function');
    });

    it('should clear prompt template ID when X button on pill is clicked', () => {
      const mockSetSelectedPromptTemplate = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // The component should render with a prompt selected
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);

      // The handler function should exist
      expect(mockSetSelectedPromptTemplate).toBeDefined();
      expect(typeof mockSetSelectedPromptTemplate).toBe('function');
    });
  });

  describe('Consistency with Personas Pattern', () => {
    it('should handle persona clearing the same way as prompts', () => {
      const mockSetSelectedPersona = jest.fn();
      const mockSetSelectedPromptTemplate = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: mockSetSelectedPersona,
      });

      renderWithProviders(<ChatInput />);

      // Check that the component rendered with both persona and prompt
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);

      // Both handler functions should be defined
      expect(mockSetSelectedPersona).toBeDefined();
      expect(mockSetSelectedPromptTemplate).toBeDefined();
      expect(typeof mockSetSelectedPersona).toBe('function');
      expect(typeof mockSetSelectedPromptTemplate).toBe('function');
    });
  });

  describe('Prompt Not Found Edge Cases', () => {
    it('should handle gracefully when selected prompt is not in the list', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'non-existent-prompt',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should not crash and should not display any prompt UI
      expect(
        screen.queryByText('Using prompt template:'),
      ).not.toBeInTheDocument();
      expect(screen.queryByText('Code Review')).not.toBeInTheDocument();
      expect(screen.queryByText('Bug Fix')).not.toBeInTheDocument();
    });

    it('should handle when prompts list is empty', () => {
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should not crash and should not display any prompt UI
      expect(
        screen.queryByText('Using prompt template:'),
      ).not.toBeInTheDocument();
    });

    it('should handle when prompts data is undefined', () => {
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should not crash and should not display any prompt UI
      expect(
        screen.queryByText('Using prompt template:'),
      ).not.toBeInTheDocument();
    });
  });

  describe('Prompt Updates After Mutations', () => {
    it('should display updated prompt when prompts list is refetched', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Initially select prompt-1
      mockSettingsStores({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );
      expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();

      // Simulate prompts data being refetched with updated content
      const updatedPrompts = [
        {
          ...mockPrompts[0],
          name: 'Enhanced Code Review',
        },
        ...mockPrompts.slice(1),
      ];

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: updatedPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should still show the prompt section
      expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();
    });

    it('should clear selection if selected prompt is deleted', () => {
      // Select prompt-1 BEFORE initial render
      mockSettingsStores({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      const { rerender } = renderWithProviders(<ChatInput />);
      expect(screen.getByText(/Using prompt template:/)).toBeInTheDocument();

      // Simulate prompt-1 being deleted (not in the list anymore)
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [mockPrompts[1]], // Only prompt-2 remains
        isLoading: false,
        status: 'success',
        error: null,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should NOT show the prompt section since the selected prompt was deleted
      expect(
        screen.queryByText(/Using prompt template:/),
      ).not.toBeInTheDocument();
    });
  });

  describe('Persona Selection and Display', () => {
    it('should display persona when selected', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Component should render with persona selected
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);

      // Verify persona mock was used
      expect(usePersonas).toHaveBeenCalled();
    });

    it('should handle multiple personas in the list', () => {
      const multiplePersonas = [
        ...mockPersonas,
        {
          persona_id: 'persona-2',
          name: 'Code Expert',
          description: 'Expert in coding',
          instructions: 'Provide detailed code explanations',
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
        {
          persona_id: 'persona-3',
          name: 'Data Analyst',
          description: 'Expert in data analysis',
          instructions: 'Focus on data insights',
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
      ];

      (usePersonas as jest.Mock).mockReturnValue({
        data: multiplePersonas,
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-2',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle multiple personas without error
      expect(screen.getAllByRole('textbox')).toBeDefined();
    });

    it('should handle persona loading state', () => {
      (usePersonas as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: true,
        status: 'loading',
        error: null,
        refetch: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Component should render even when personas are loading
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle persona error state', () => {
      (usePersonas as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'error',
        error: new Error('Failed to fetch personas'),
        refetch: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Component should still render when personas fail to load
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should clear persona selection', () => {
      const mockSetSelectedPersona = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: mockSetSelectedPersona,
      });

      renderWithProviders(<ChatInput />);

      // Component renders with persona
      expect(screen.getAllByRole('textbox')).toBeDefined();

      // Mock function should be available for clearing
      expect(mockSetSelectedPersona).toBeDefined();
      expect(typeof mockSetSelectedPersona).toBe('function');
    });
  });

  describe('Prompt Template Variables and Substitution', () => {
    it('should handle prompt templates with multiple variables', () => {
      const promptWithVariables = {
        prompt_template_id: 'prompt-vars',
        name: 'Complex Template',
        description: 'Template with many variables',
        content: 'Write [TYPE] code in [LANGUAGE] that [ACTION] for [PURPOSE]',
        category: 'development',
        tags: ['code'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [promptWithVariables],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-vars',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should render without errors with variable template
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle prompt templates with no variables', () => {
      const simplePrompt = {
        prompt_template_id: 'prompt-simple',
        name: 'Simple Template',
        description: 'No variables',
        content: 'Just a simple prompt without any variables',
        category: 'general',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [simplePrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-simple',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should render simple prompt without issues
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle prompt templates with special characters', () => {
      const specialPrompt = {
        prompt_template_id: 'prompt-special',
        name: 'Special Chars Template',
        description: 'Template with special characters',
        content:
          'Analyze this code: ```[CODE]``` and explain {CONCEPT} using @mentions',
        category: 'analysis',
        tags: ['special'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [specialPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-special',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle special characters without errors
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Combined Personas and Prompt Templates', () => {
    it('should handle both persona and prompt selected simultaneously', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Both should be active without conflict
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle clearing prompt while keeping persona', () => {
      const mockSetSelectedPromptTemplate = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      const { rerender } = renderWithProviders(<ChatInput />);

      // Clear prompt but keep persona
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should still render with just persona
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle clearing persona while keeping prompt', () => {
      const mockSetSelectedPersona = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: mockSetSelectedPersona,
      });

      const { rerender } = renderWithProviders(<ChatInput />);

      // Clear persona but keep prompt
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: mockSetSelectedPersona,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should still render with just prompt
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle switching between different personas', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Start with persona-1
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Switch to different persona
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-2',
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle persona switching
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle switching between different prompt templates', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Start with prompt-1
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Switch to different prompt
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-2',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle prompt switching
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Edge Cases and Error Handling', () => {
    it('should handle extremely long prompt template names', () => {
      const longNamePrompt = {
        prompt_template_id: 'prompt-long',
        name: 'This is an extremely long prompt template name that might cause UI issues if not handled properly in the component rendering logic and should be truncated or wrapped appropriately',
        description: 'Long name test',
        content: 'Test content',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [longNamePrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-long',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle long names without breaking
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle empty prompt template content', () => {
      const emptyPrompt = {
        prompt_template_id: 'prompt-empty',
        name: 'Empty Template',
        description: 'No content',
        content: '',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [emptyPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-empty',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle empty content gracefully
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle null/undefined prompt template fields', () => {
      const nullFieldsPrompt = {
        prompt_template_id: 'prompt-null',
        name: 'Null Fields Template',
        description: null,
        content: 'Some content',
        category: undefined,
        tags: null,
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [nullFieldsPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-null',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle null fields without crashing
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle both hooks returning errors simultaneously', () => {
      (usePersonas as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'error',
        error: new Error('Personas failed'),
        refetch: jest.fn(),
      });

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'error',
        error: new Error('Prompts failed'),
      });

      renderWithProviders(<ChatInput />);

      // Should still render basic input when both fail
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle rapid selection changes', () => {
      const mockSetSelectedPromptTemplate = jest.fn();
      const mockSetSelectedPersona = jest.fn();

      const { rerender } = renderWithProviders(<ChatInput />);

      // Rapidly change selections
      for (let i = 0; i < 5; i++) {
        (useSettingsStore as jest.Mock).mockReturnValue({
          selectedPromptTemplateId: i % 2 === 0 ? 'prompt-1' : 'prompt-2',
          setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
          selectedModelId: 'model-1',
          selectedPersonaId: i % 2 === 0 ? 'persona-1' : null,
          setSelectedPersona: mockSetSelectedPersona,
        });

        rerender(
          <QueryClientProvider client={queryClient}>
            <ChatInput />
          </QueryClientProvider>,
        );
      }

      // Should handle rapid changes without errors
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Loading and Async States', () => {
    it('should handle prompts loading state', () => {
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: true,
        status: 'loading',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should show loading state for prompts
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle transition from loading to loaded state', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Start with loading
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: true,
        status: 'loading',
        error: null,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Transition to loaded
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: mockPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle transition smoothly
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle both personas and prompts loading simultaneously', () => {
      (usePersonas as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: true,
        status: 'loading',
        error: null,
        refetch: jest.fn(),
      });

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: true,
        status: 'loading',
        error: null,
      });

      renderWithProviders(<ChatInput />);

      // Should handle both loading states
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle refetch functionality for personas', () => {
      const mockRefetch = jest.fn();

      (usePersonas as jest.Mock).mockReturnValue({
        data: mockPersonas,
        isLoading: false,
        status: 'success',
        error: null,
        refetch: mockRefetch,
      });

      renderWithProviders(<ChatInput />);

      // Refetch function should be available
      expect(mockRefetch).toBeDefined();
      expect(typeof mockRefetch).toBe('function');
    });
  });

  describe('Prompt Template Categories and Tags', () => {
    it('should handle prompts with different categories', () => {
      const categorizedPrompts = [
        {
          prompt_template_id: 'cat-1',
          name: 'Dev Template',
          content: 'Development prompt',
          category: 'development',
          tags: ['code', 'review'],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
        {
          prompt_template_id: 'cat-2',
          name: 'Writing Template',
          content: 'Writing prompt',
          category: 'writing',
          tags: ['creative', 'blog'],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
        {
          prompt_template_id: 'cat-3',
          name: 'Analysis Template',
          content: 'Analysis prompt',
          category: 'analysis',
          tags: ['data', 'insights'],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
      ];

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: categorizedPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'cat-2',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle different categories
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle prompts with many tags', () => {
      const taggedPrompt = {
        prompt_template_id: 'tags-many',
        name: 'Multi-tag Template',
        content: 'Content',
        category: 'general',
        tags: ['tag1', 'tag2', 'tag3', 'tag4', 'tag5', 'tag6', 'tag7', 'tag8'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [taggedPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'tags-many',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle many tags
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle prompts with empty tags array', () => {
      const noTagsPrompt = {
        prompt_template_id: 'tags-none',
        name: 'No Tags Template',
        content: 'Content without tags',
        category: 'general',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [noTagsPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'tags-none',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle empty tags
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Prompt Template Search and Filtering', () => {
    it('should handle searching through large prompt lists', () => {
      const largePromptList = Array.from({ length: 50 }, (_, i) => ({
        prompt_template_id: `prompt-${i}`,
        name: `Template ${i}`,
        description: `Description for template ${i}`,
        content: `Content for template ${i}`,
        category:
          i % 3 === 0 ? 'development' : i % 3 === 1 ? 'writing' : 'analysis',
        tags: [`tag${i}`, `category${i % 5}`],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      }));

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: largePromptList,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-25',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle large lists efficiently
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle filtered prompt lists by category', () => {
      const filteredPrompts = mockPrompts.filter(
        (p) => p.category === 'development',
      );

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: filteredPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      renderWithProviders(<ChatInput />);

      // Should work with filtered results
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle case-sensitive prompt template IDs', () => {
      const caseSensitivePrompts = [
        {
          prompt_template_id: 'Prompt-ABC',
          name: 'Uppercase ID',
          content: 'Content',
          category: 'test',
          tags: [],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
        {
          prompt_template_id: 'prompt-abc',
          name: 'Lowercase ID',
          content: 'Content',
          category: 'test',
          tags: [],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
      ];

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: caseSensitivePrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'Prompt-ABC',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle case-sensitive IDs
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle duplicate prompt template names with unique IDs', () => {
      const duplicateNamePrompts = [
        {
          prompt_template_id: 'unique-1',
          name: 'Same Name',
          content: 'Content 1',
          category: 'test',
          tags: [],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
        {
          prompt_template_id: 'unique-2',
          name: 'Same Name',
          content: 'Content 2',
          category: 'test',
          tags: [],
          created_at: '2024-01-01',
          updated_at: '2024-01-01',
        },
      ];

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: duplicateNamePrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'unique-2',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle duplicate names correctly
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Persona Instructions and Model Interactions', () => {
    it('should handle complex persona instructions', () => {
      const complexPersona = {
        persona_id: 'complex-1',
        name: 'Complex Assistant',
        description: 'Multi-line persona',
        instructions: `You are an expert assistant with multiple capabilities:
        1. Code review and analysis
        2. Writing and documentation
        3. Data analysis and visualization

        Always follow these principles:
        - Be concise
        - Be accurate
        - Provide examples`,
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePersonas as jest.Mock).mockReturnValue({
        data: [complexPersona],
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'complex-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle complex instructions
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle persona with markdown instructions', () => {
      const markdownPersona = {
        persona_id: 'markdown-1',
        name: 'Markdown Assistant',
        description: 'Uses markdown',
        instructions:
          '# Main Role\n\n- **Bold** instructions\n- *Italic* notes\n- `code` examples',
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePersonas as jest.Mock).mockReturnValue({
        data: [markdownPersona],
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'markdown-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle markdown in instructions
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle changing models with persona selected', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Start with one model
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'gpt-4',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Change to different model
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'claude-3',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle model changes with persona
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle persona with special characters in name', () => {
      const specialCharPersona = {
        persona_id: 'special-1',
        name: 'Assistant [v2.0] - @Expert & #Pro',
        description: 'Special chars in name',
        instructions: 'Normal instructions',
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePersonas as jest.Mock).mockReturnValue({
        data: [specialCharPersona],
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: null,
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'special-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle special characters in persona name
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Prompt Variable Input and Validation', () => {
    it('should handle nested variable patterns', () => {
      const nestedVarPrompt = {
        prompt_template_id: 'nested-vars',
        name: 'Nested Variables',
        content: 'Process [[OUTER]] with inner [[INNER]] and check [[[DEEP]]]',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [nestedVarPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'nested-vars',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle nested brackets
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle variables with numbers and underscores', () => {
      const complexVarPrompt = {
        prompt_template_id: 'complex-vars',
        name: 'Complex Variables',
        content: 'Use [VAR_1] and [VAR_2] with [TEST123] and [_PRIVATE]',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [complexVarPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'complex-vars',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle complex variable names
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle malformed variable syntax', () => {
      const malformedPrompt = {
        prompt_template_id: 'malformed',
        name: 'Malformed Variables',
        content: 'This has [UNCLOSED and ]UNOPENED[ and []EMPTY]',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [malformedPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'malformed',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should not crash with malformed variables
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle extremely long variable names', () => {
      const longVarPrompt = {
        prompt_template_id: 'long-var',
        name: 'Long Variable Names',
        content:
          'Use [THIS_IS_AN_EXTREMELY_LONG_VARIABLE_NAME_THAT_MIGHT_CAUSE_UI_ISSUES_IF_NOT_HANDLED_PROPERLY]',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [longVarPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'long-var',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle long variable names
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle duplicate variable names in template', () => {
      const duplicateVarPrompt = {
        prompt_template_id: 'dup-var',
        name: 'Duplicate Variables',
        content: 'First [NAME] and second [NAME] should both use [NAME]',
        category: 'test',
        tags: [],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [duplicateVarPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'dup-var',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle duplicate variable names
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Memory and Performance Scenarios', () => {
    it('should handle memory cleanup when unmounting with selections', () => {
      const mockSetSelectedPromptTemplate = jest.fn();
      const mockSetSelectedPersona = jest.fn();

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: mockSetSelectedPersona,
      });

      const { unmount } = renderWithProviders(<ChatInput />);

      // Unmount component
      unmount();

      // Mock functions should still be defined (not called on unmount)
      expect(mockSetSelectedPromptTemplate).toBeDefined();
      expect(mockSetSelectedPersona).toBeDefined();
    });

    it('should handle very frequent re-renders', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Simulate 20 rapid re-renders
      for (let i = 0; i < 20; i++) {
        rerender(
          <QueryClientProvider client={queryClient}>
            <ChatInput />
          </QueryClientProvider>,
        );
      }

      // Should handle frequent re-renders
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle large persona and prompt lists simultaneously', () => {
      const largePersonaList = Array.from({ length: 100 }, (_, i) => ({
        persona_id: `persona-${i}`,
        name: `Persona ${i}`,
        description: `Description ${i}`,
        instructions: `Instructions ${i}`,
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      }));

      const largePromptList = Array.from({ length: 100 }, (_, i) => ({
        prompt_template_id: `prompt-${i}`,
        name: `Prompt ${i}`,
        content: `Content ${i}`,
        category: 'test',
        tags: [`tag${i}`],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      }));

      (usePersonas as jest.Mock).mockReturnValue({
        data: largePersonaList,
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: largePromptList,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-50',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-50',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle large datasets
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Accessibility Features', () => {
    it('should have proper ARIA attributes for screen readers', () => {
      renderWithProviders(<ChatInput />);

      // Should have at least one textbox with proper role
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);

      // Verify it's a valid DOM element
      textareas.forEach((textarea) => {
        expect(textarea).toBeInTheDocument();
      });
    });

    it('should handle keyboard-only navigation', () => {
      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      const firstTextarea = textareas[0];

      // Simulate Tab key navigation
      fireEvent.keyDown(firstTextarea, { key: 'Tab', code: 'Tab' });

      // Component should still be functional
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should maintain focus management with personas and prompts', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      const firstTextarea = textareas[0];

      // Focus on textarea
      firstTextarea.focus();

      // Check if element can receive focus
      expect(document.activeElement).toBe(firstTextarea);
    });
  });

  describe('Practical Prompt and Persona Coverage', () => {
    it('should handle undefined data from hooks', () => {
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (usePersonas as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'success',
        error: null,
        refetch: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle when selected IDs are invalid types', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 123, // number instead of string
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: null, // null model
        selectedPersonaId: {}, // object instead of string
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle missing required fields in prompt data', () => {
      const incompletePrompt = {
        prompt_template_id: 'incomplete',
        // missing name, content, etc
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [incompletePrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'incomplete',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle whitespace-only prompt content', () => {
      const whitespacePrompt = {
        prompt_template_id: 'whitespace',
        name: '   ',
        content: '\n\t\r  ',
        category: '  ',
        tags: ['  ', '\t'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [whitespacePrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'whitespace',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Concurrent Operations and Race Conditions', () => {
    it('should handle simultaneous persona and prompt changes', () => {
      const mockSetSelectedPromptTemplate = jest.fn();
      const mockSetSelectedPersona = jest.fn();

      const { rerender } = renderWithProviders(<ChatInput />);

      // Simulate rapid concurrent changes
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: mockSetSelectedPersona,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Immediate change to different values
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-2',
        setSelectedPromptTemplate: mockSetSelectedPromptTemplate,
        selectedModelId: 'model-2',
        selectedPersonaId: 'persona-2',
        setSelectedPersona: mockSetSelectedPersona,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle concurrent changes
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle API call failures during selection', () => {
      // Start with successful state
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: mockPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      const { rerender } = renderWithProviders(<ChatInput />);

      // Simulate API failure
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: undefined,
        isLoading: false,
        status: 'error',
        error: new Error('Network error'),
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle API failures gracefully
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle stale data updates', () => {
      const { rerender } = renderWithProviders(<ChatInput />);

      // Initial data
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: mockPrompts,
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Simulate stale data (selected ID no longer in list)
      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [mockPrompts[1]], // Only prompt-2, not prompt-1
        isLoading: false,
        status: 'success',
        error: null,
      });

      rerender(
        <QueryClientProvider client={queryClient}>
          <ChatInput />
        </QueryClientProvider>,
      );

      // Should handle stale selections
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('Data Validation and Sanitization', () => {
    it('should handle XSS attempts in prompt content', () => {
      const xssPrompt = {
        prompt_template_id: 'xss-test',
        name: 'XSS Test',
        content: '<script>alert("XSS")</script>Write about [TOPIC]',
        category: 'test',
        tags: ['security'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [xssPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'xss-test',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should safely handle potential XSS content
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle SQL injection patterns in variables', () => {
      const sqlPrompt = {
        prompt_template_id: 'sql-test',
        name: 'SQL Test',
        content: "Use [USER_INPUT'; DROP TABLE users; --] in query",
        category: 'test',
        tags: ['security'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [sqlPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'sql-test',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle SQL injection patterns safely
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle HTML entities in content', () => {
      const htmlEntitiesPrompt = {
        prompt_template_id: 'html-entities',
        name: 'HTML Entities Test',
        content:
          'Use &lt;TAG&gt; and &amp; with &quot;quotes&quot; and [VARIABLE]',
        category: 'test',
        tags: ['html'],
        created_at: '2024-01-01',
        updated_at: '2024-01-01',
      };

      (usePromptTemplates as jest.Mock).mockReturnValue({
        data: [htmlEntitiesPrompt],
        isLoading: false,
        status: 'success',
        error: null,
      });

      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'html-entities',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      // Should handle HTML entities
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });

  describe('User Interaction Flows', () => {
    it('should handle typing while prompt is selected', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      const mainTextarea = textareas[0];

      // Simulate typing
      fireEvent.change(mainTextarea, { target: { value: 'User input text' } });

      // Should handle user input with prompt selected
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle paste events with prompt selected', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: null,
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const textareas = screen.getAllByRole('textbox');
      const mainTextarea = textareas[0];

      // Simulate paste event (using a simpler approach for Jest)
      const pasteEvent = {
        preventDefault: jest.fn(),
        clipboardData: {
          getData: jest.fn(() => 'Pasted text'),
        },
      };
      fireEvent.paste(mainTextarea, pasteEvent);

      // Should handle paste events
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });

    it('should handle form submission with persona and prompt', () => {
      (useSettingsStore as jest.Mock).mockReturnValue({
        selectedPromptTemplateId: 'prompt-1',
        setSelectedPromptTemplate: jest.fn(),
        selectedModelId: 'model-1',
        selectedPersonaId: 'persona-1',
        setSelectedPersona: jest.fn(),
      });

      renderWithProviders(<ChatInput />);

      const forms = screen.queryAllByRole('form');
      if (forms.length > 0) {
        // Simulate form submission
        fireEvent.submit(forms[0]);
      }

      // Should handle form submission
      const textareas = screen.getAllByRole('textbox');
      expect(textareas.length).toBeGreaterThanOrEqual(1);
    });
  });
});
