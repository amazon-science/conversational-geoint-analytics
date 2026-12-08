'use client';

import React, { createContext, useContext } from 'react';
import {
  registerEventRenderer,
  getEventRenderer as getCoreEventRenderer,
  renderEvent,
  hasEventRenderer as hasCoreEventRenderer,
  getRegisteredEventTypes as getCoreRegisteredEventTypes,
  initializeEventRenderers,
} from '@/lib/store/core-registry';
import type { EventRendererProps } from '@/lib/services/streaming-types';
import { PluginRegistryContext, type PluginRegistry } from '@fangorn/plugins';

export const EventRendererContext = createContext({
  registerRenderer: registerEventRenderer,
  getRenderer: getCoreEventRenderer,
  hasRenderer: hasCoreEventRenderer,
  renderEvent,
  getRegisteredTypes: getCoreRegisteredEventTypes,
});

export function useEventRendererRegistry() {
  return useContext(EventRendererContext);
}

/** Leaf hook: bridges plugin event renderers into core-registry (approved useEffect) */
function useRendererBridge(pluginRegistry: PluginRegistry | null) {
  React.useEffect(() => {
    if (!pluginRegistry) {
      console.warn('RegistryProvider: no PluginRegistry found, event renderers will not be initialized');
      return;
    }

    const rendererMap: Record<string, React.ComponentType<EventRendererProps>> = {};
    // tool_call/tool_return are deliberately unregistered — they are paired
    // into tool_activity before anything renders — so they are not looked up.
    const eventTypes = [
      'content', 'reasoning', 'response_start', 'response_end',
      'status', 'error', 'tool_activity',
      'metadata', 'document', 'citation', 'artifact', 'ui_action',
    ];

    for (const eventType of eventTypes) {
      const renderer = pluginRegistry.getEventRenderer(eventType);
      if (renderer) {
        rendererMap[eventType] = renderer as React.ComponentType<EventRendererProps>;
      }
    }

    const count = Object.keys(rendererMap).length;
    if (count > 0) {
      initializeEventRenderers(rendererMap);
      console.debug(`RegistryProvider: bridged ${count} event renderers from PluginRegistry`);
    } else {
      console.debug('RegistryProvider: no event renderers from PluginRegistry yet, will retry on subscription');
    }

    // Subscribe to registry changes so late-activated plugins are picked up
    const unsub = pluginRegistry.subscribe(() => {
      const updatedMap: Record<string, React.ComponentType<EventRendererProps>> = {};
      for (const eventType of eventTypes) {
        const renderer = pluginRegistry.getEventRenderer(eventType);
        if (renderer) {
          updatedMap[eventType] = renderer as React.ComponentType<EventRendererProps>;
        }
      }
      if (Object.keys(updatedMap).length > 0) {
        initializeEventRenderers(updatedMap);
      }
    });

    return unsub;
  }, [pluginRegistry]);
}

/**
 * Registry provider — bridges event renderers from the PluginRegistry
 * into the legacy core-registry so existing consumers (event-stream.tsx, etc.)
 * continue to work unchanged.
 */
export const RegistryProvider: React.FC<{
  children: React.ReactNode;
}> = ({ children }) => {
  const pluginRegistry = useContext(PluginRegistryContext);

  useRendererBridge(pluginRegistry);

  return (
    <EventRendererContext.Provider
      value={{
        registerRenderer: registerEventRenderer,
        getRenderer: getCoreEventRenderer,
        hasRenderer: hasCoreEventRenderer,
        renderEvent,
        getRegisteredTypes: getCoreRegisteredEventTypes,
      }}
    >
      {children}
    </EventRendererContext.Provider>
  );
};

export default RegistryProvider;
