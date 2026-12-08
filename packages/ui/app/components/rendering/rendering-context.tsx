'use client';

import React, {
  createContext,
  useContext,
  useState,
  useCallback,
  ReactNode,
} from 'react';
import { StreamingEvent } from '@/lib/services/streaming-types';

interface RenderingPreferences {
  // Display preferences
  inlineDocuments: boolean;
  inlineCitations: boolean;
  sidebarVisible: boolean;
  showEventTimestamps: boolean;
  showEventTypes: boolean;

  // Expanded state tracking
  expandedEvents: Record<string, boolean>;

  // Actions
  toggleEventExpansion: (eventId: string) => void;
  toggleSidebar: () => void;
  setInlineDocuments: (show: boolean) => void;
  setInlineCitations: (show: boolean) => void;

  // Rendering context helpers
  getEventKey: (event: StreamingEvent) => string;
  isEventExpanded: (event: StreamingEvent) => boolean;
}

const DEFAULT_PREFERENCES: Omit<
  RenderingPreferences,
  | 'toggleEventExpansion'
  | 'toggleSidebar'
  | 'setInlineDocuments'
  | 'setInlineCitations'
  | 'getEventKey'
  | 'isEventExpanded'
> = {
  inlineDocuments: true,
  inlineCitations: true,
  sidebarVisible: true,
  showEventTimestamps: false,
  showEventTypes: false,
  expandedEvents: {},
};

const RenderingContext = createContext<RenderingPreferences>({
  ...DEFAULT_PREFERENCES,
  toggleEventExpansion: () => {},
  toggleSidebar: () => {},
  setInlineDocuments: () => {},
  setInlineCitations: () => {},
  getEventKey: () => '',
  isEventExpanded: () => false,
});

/** Leaf hook: debounced save to localStorage (approved useEffect) */
function useDebouncedLocalStorageSave(key: string, value: unknown) {
  React.useEffect(() => {
    if (typeof window === 'undefined') return;
    const timeout = setTimeout(() => {
      try {
        localStorage.setItem(key, JSON.stringify(value));
      } catch (e) {
        console.error(`Failed to save ${key} to localStorage:`, e);
      }
    }, 500);
    return () => clearTimeout(timeout);
  }, [key, value]);
}

export const RenderingProvider: React.FC<{ children: ReactNode }> = ({
  children,
}) => {
  const [preferences, setPreferences] = useState<typeof DEFAULT_PREFERENCES>(
    () => {
    if (typeof window !== 'undefined') {
      try {
        const savedPrefs = localStorage.getItem('rendering-preferences');
        if (savedPrefs) {
          return { ...DEFAULT_PREFERENCES, ...JSON.parse(savedPrefs) };
        }
      } catch (e) {
        console.error(
          'Failed to load rendering preferences from localStorage:',
          e,
        );
      }
    }
    return DEFAULT_PREFERENCES;
  });

  useDebouncedLocalStorageSave('rendering-preferences', preferences);

  const toggleEventExpansion = useCallback((eventId: string) => {
    setPreferences((prev) => ({
      ...prev,
      expandedEvents: {
        ...prev.expandedEvents,
        [eventId]: !prev.expandedEvents[eventId],
      },
    }));
  }, []);

  const toggleSidebar = useCallback(() => {
    setPreferences((prev) => ({
      ...prev,
      sidebarVisible: !prev.sidebarVisible,
    }));
  }, []);

  const setInlineDocuments = useCallback((show: boolean) => {
    setPreferences((prev) => ({
      ...prev,
      inlineDocuments: show,
    }));
  }, []);

  const setInlineCitations = useCallback((show: boolean) => {
    setPreferences((prev) => ({
      ...prev,
      inlineCitations: show,
    }));
  }, []);

  // Cached timestamp for random suffixes - we only need one per render
  const [randomSuffix] = React.useState(
    () => `${Date.now()}-${Math.random().toString(36).substring(2, 9)}`,
  );

  // Get a unique key for an event - optimized to avoid excessive Date.now() calls
  const getEventKey = useCallback(
    (event: StreamingEvent): string => {
      const type = event.type || 'unknown';
      const responseId = event.response_id || 'no-id';
      const sequence = event.sequence || '';

      const uniqueSuffix = sequence ? sequence.toString() : randomSuffix;

      return `${type}-${responseId}-${uniqueSuffix}`;
    },
    [randomSuffix],
  );

  const isEventExpanded = useCallback(
    (event: StreamingEvent): boolean => {
      // Use the same logic as getEventKey for consistency
      const type = event.type || 'unknown';
      const responseId = event.response_id || 'no-id';
      const sequence = event.sequence || '';
      const uniqueSuffix = sequence ? sequence.toString() : '';

      const key = `${type}-${responseId}-${uniqueSuffix}`;
      return !!preferences.expandedEvents[key];
    },
    [preferences.expandedEvents],
  );

  const value = React.useMemo(
    () => ({
      ...preferences,
      toggleEventExpansion,
      toggleSidebar,
      setInlineDocuments,
      setInlineCitations,
      getEventKey,
      isEventExpanded,
    }),
    [
      preferences,
      toggleEventExpansion,
      toggleSidebar,
      setInlineDocuments,
      setInlineCitations,
      getEventKey,
      isEventExpanded,
    ],
  );

  return (
    <RenderingContext.Provider value={value}>
      {children}
    </RenderingContext.Provider>
  );
};

export const useRenderingPreferences = () => useContext(RenderingContext);

export default RenderingProvider;
