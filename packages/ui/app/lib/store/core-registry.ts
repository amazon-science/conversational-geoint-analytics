/**
 * A unified registry system for Streaming handlers, event renderers, and store instances.
 */

import {
  StreamingEvent,
  EventRendererProps,
} from '@/lib/services/streaming-types';
import React from 'react';

// Streaming handler registry

let handlersInitialized = false;
let handlerInitCount = 0;

const handlerInitTimeStamps: number[] = [];
const handlerInitStackTraces: string[] = [];

function getStackTrace(): string {
  const stack = new Error().stack || '';
  return stack.split('\n').slice(2).join('\n');
}

function timestamp(): string {
  return new Date().toISOString();
}

export const handlerRegistry = {
  isInitialized: () => handlersInitialized,

  markInitialized: () => {
    handlersInitialized = true;
    handlerInitCount++;
    handlerInitTimeStamps.push(Date.now());
    handlerInitStackTraces.push(getStackTrace());
    console.log(
      `[${timestamp()}] Streaming handlers marked as initialized (count: ${handlerInitCount})`,
    );
  },

  getInitCount: () => handlerInitCount,

  getDebugInfo: () => ({
    handlersInitialized,
    handlerInitCount,
    storeCreationCount,
    authLogoutListenerCount,
    handlerInitTimeStamps,
    handlerInitStackTraces,
  }),
};

// Store instance registry

let messageStoreInstance: any = null;
let storeCreationCount = 0;

export const storeRegistry = {
  hasStoreInstance: () => messageStoreInstance !== null,

  getStoreInstance: () => messageStoreInstance,

  registerStoreInstance: (instance: any) => {
    messageStoreInstance = instance;
    storeCreationCount++;
    console.log(
      `[${timestamp()}] Store instance registered (count: ${storeCreationCount})`,
    );
    return instance;
  },

  getStoreCreationCount: () => storeCreationCount,
};

// Event listener registry

let authLogoutListenerCount = 0;

export const listenerRegistry = {
  registerAuthLogoutListener: () => {
    authLogoutListenerCount++;
    console.log(
      `[${timestamp()}] Auth logout listener registered (count: ${authLogoutListenerCount})`,
    );
    return authLogoutListenerCount;
  },

  getAuthLogoutListenerCount: () => authLogoutListenerCount,
};

// Event renderer registry

const eventRenderers: Record<
  string,
  React.ComponentType<EventRendererProps>
> = {};
let renderersRegistered = false;

/**
 * Falls back to BaseEventRenderer if no specific renderer is registered
 */
export function getEventRenderer(
  eventType: string,
): React.ComponentType<EventRendererProps> {
  return eventRenderers[eventType] || null;
}

export function registerEventRenderer(
  eventType: string,
  renderer: React.ComponentType<EventRendererProps>,
): void {
  eventRenderers[eventType] = renderer;
  console.debug(`Registered renderer for event type: ${eventType}`);
}

export function hasEventRenderer(eventType: string): boolean {
  return eventType in eventRenderers;
}

export function renderEvent(
  event: StreamingEvent,
  props: Omit<EventRendererProps, 'event'> = {},
): React.ReactNode {
  const Renderer = getEventRenderer(event.type);
  if (!Renderer) {
    console.warn(`No renderer found for event type: ${event.type}`);
    return null;
  }
  return React.createElement(Renderer, { event, ...props });
}

export function getRegisteredEventTypes(): string[] {
  return Object.keys(eventRenderers);
}

/**
 * Idempotent: no-op when the renderers are already registered.
 */
export function initializeEventRenderers(
  renderers: Record<string, React.ComponentType<EventRendererProps>>,
): boolean {
  if (renderersRegistered) {
    console.debug('Event renderers already registered, skipping');
    return false;
  }

  Object.entries(renderers).forEach(([type, renderer]) => {
    registerEventRenderer(type, renderer);
  });

  renderersRegistered = true;
  console.debug('Event renderers registered successfully');
  return true;
}

export function areEventRenderersInitialized(): boolean {
  return renderersRegistered;
}

/**
 * Reset the registry (primarily for testing)
 */
export function resetEventRegistry(): void {
  Object.keys(eventRenderers).forEach((key) => {
    delete eventRenderers[key];
  });
  renderersRegistered = false;
}

console.log(`[${timestamp()}] Unified core registry module loaded`);
