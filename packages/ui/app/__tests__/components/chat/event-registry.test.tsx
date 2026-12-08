import React from 'react';
import { render } from '@testing-library/react';
import '@testing-library/jest-dom';
import {
  getEventRenderer,
  registerEventRenderer,
  hasEventRenderer,
  getRegisteredEventTypes,
  resetEventRegistry,
  renderEvent,
  initializeEventRenderers,
  areEventRenderersInitialized,
} from '@/lib/store/core-registry';
import { RenderingProvider } from '@/components/rendering/rendering-context';
// Import mock BaseEventRenderer for testing
const BaseEventRenderer = () => (
  <div data-testid="base-renderer">Base Renderer</div>
);
import {
  createContentEvent,
  createStatusEvent,
} from '@/__tests__/helpers/eventHelpers';

// Mock component for testing registry
const MockRenderer = () => <div data-testid="mock-renderer">Mock Renderer</div>;

describe('Event Registry', () => {
  // Reset registry before each test
  beforeEach(() => {
    resetEventRegistry();
  });

  describe('Registration and retrieval', () => {
    it('returns null for unregistered types', () => {
      const renderer = getEventRenderer('unregistered-type');
      expect(renderer).toBeNull();
    });

    it('registers and retrieves renderers correctly', () => {
      // Register a mock renderer
      registerEventRenderer('test-type', MockRenderer);

      // Retrieve the renderer
      const renderer = getEventRenderer('test-type');

      // Verify it's the one we registered
      expect(renderer).toBe(MockRenderer);
    });

    it('checks if renderer exists', () => {
      // Initial state - renderer doesn't exist
      expect(hasEventRenderer('test-type')).toBe(false);

      // Register a renderer
      registerEventRenderer('test-type', MockRenderer);

      // Check again - should exist now
      expect(hasEventRenderer('test-type')).toBe(true);
    });

    it('gets registered event types', () => {
      // Initial state - no renderers
      expect(getRegisteredEventTypes()).toEqual([]);

      // Register renderers
      registerEventRenderer('type1', MockRenderer);
      registerEventRenderer('type2', MockRenderer);

      // Get registered types
      const types = getRegisteredEventTypes();

      // Should have two types
      expect(types).toHaveLength(2);
      expect(types).toContain('type1');
      expect(types).toContain('type2');
    });

    it('resets the registry', () => {
      // Register renderers
      registerEventRenderer('type1', MockRenderer);
      registerEventRenderer('type2', MockRenderer);

      // Reset registry
      resetEventRegistry();

      // Registry should be empty
      expect(getRegisteredEventTypes()).toEqual([]);
      expect(hasEventRenderer('type1')).toBe(false);
      expect(hasEventRenderer('type2')).toBe(false);
    });
  });

  describe('renderEvent function', () => {
    it('renders event with appropriate renderer', () => {
      // Create a mock event
      const contentEvent = createContentEvent('Test content');

      // Create a mock renderer that outputs event type
      const TestRenderer = ({ event }: any) => (
        <div data-testid={`renderer-${event.type}`} />
      );

      // Register the renderer
      registerEventRenderer('content', TestRenderer);

      // Render the event
      const { getByTestId } = render(<>{renderEvent(contentEvent)}</>);

      // Check that the correct renderer was used
      expect(getByTestId('renderer-content')).toBeInTheDocument();
    });

    it('returns null for unregistered event types', () => {
      // Create a mock event with unregistered type
      const statusEvent = createStatusEvent('info', 'Test status');

      // Clear any existing renderers
      resetEventRegistry();

      // Rendering should return null for unregistered types
      const result = renderEvent(statusEvent);
      expect(result).toBeNull();
    });
  });

  describe('EventRenderers initialization', () => {
    it('initializes event renderers', () => {
      // Reset the registry first
      resetEventRegistry();

      // Check initial state
      expect(areEventRenderersInitialized()).toBe(false);

      // Initialize with test renderers
      const renderers = {
        'test-type': MockRenderer,
        base: BaseEventRenderer,
      };

      const result = initializeEventRenderers(renderers);

      // Should return true on first initialization
      expect(result).toBe(true);

      // Should be marked as initialized
      expect(areEventRenderersInitialized()).toBe(true);

      // Check registered types
      const types = getRegisteredEventTypes();
      expect(types).toContain('test-type');
      expect(types).toContain('base');

      // Try to initialize again
      const secondResult = initializeEventRenderers({
        'another-type': MockRenderer,
      });

      // Should return false on subsequent calls
      expect(secondResult).toBe(false);

      // Should not register the new renderer
      expect(getRegisteredEventTypes()).not.toContain('another-type');
    });
  });

  describe('RenderingProvider context', () => {
    it('wraps event rendering functionality', () => {
      // Reset and initialize registry
      resetEventRegistry();
      initializeEventRenderers({
        'test-type': MockRenderer,
      });

      // Create a test event
      const testEvent = createContentEvent('Test content');
      testEvent.type = 'test-type' as any;

      // Render event within RenderingProvider
      const { getByTestId } = render(
        <RenderingProvider>{renderEvent(testEvent)}</RenderingProvider>,
      );

      // Should find the mock renderer
      expect(getByTestId('mock-renderer')).toBeInTheDocument();
    });
  });
});
