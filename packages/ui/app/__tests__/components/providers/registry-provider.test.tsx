/**
 * Contract for components/providers/registry-provider.tsx
 *
 * Exports:
 *  - EventRendererContext / useEventRendererRegistry() — expose the
 *    core-registry event renderer API (registerRenderer, getRenderer,
 *    hasRenderer, renderEvent, getRegisteredTypes) to the tree.
 *  - <RegistryProvider> — renders children and BRIDGES event renderers
 *    contributed to the PluginRegistry (from PluginRegistryContext) into the
 *    legacy core-registry so existing consumers keep working.
 *
 * Observable contract:
 *  1. Children render; useEventRendererRegistry() functions operate on the
 *     shared core-registry (registering via the hook makes the renderer
 *     visible to core-registry consumers, renderEvent produces the
 *     registered component's output, unknown types resolve to null).
 *  2. On mount with a PluginRegistry in context, renderers for the KNOWN
 *     streaming event types (content, status, tool_call, ...) are copied
 *     into the core-registry; renderers for unknown event types are NOT.
 *  3. Without a PluginRegistry (context null), a console warning is emitted
 *     and no renderers are initialized.
 *  4. If the PluginRegistry has no renderers at mount, the provider
 *     subscribes to registry changes: a plugin activated LATER gets its
 *     renderers bridged into the core-registry.
 *  5. On unmount the subscription is removed — later plugin activations no
 *     longer touch the core-registry.
 *
 * Boundaries: the PluginRegistry is real (workspace package); the
 * FangornClient it wraps is a stub (network boundary). core-registry is the
 * real shared module (reset between tests via resetEventRegistry()).
 */

import React from 'react';
import { render, screen, act } from '@testing-library/react';
import '@testing-library/jest-dom';

import RegistryProvider, {
  useEventRendererRegistry,
} from '@/components/providers/registry-provider';
import {
  getEventRenderer,
  hasEventRenderer,
  getRegisteredEventTypes,
  resetEventRegistry,
} from '@/lib/store/core-registry';
import {
  PluginRegistry,
  PluginRegistryContext,
  type PluginManifest,
} from '@fangorn/plugins';
import type { EventRendererProps } from '@/lib/services/streaming-types';
import type { StreamingEvent } from '@fangorn/core';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const fakeClient = { __fake: true } as never;
const stubDeps = {
  getState: {} as never,
  ops: {} as never,
  on: {} as never,
};

function makeRegistry(): PluginRegistry {
  return new PluginRegistry(fakeClient, stubDeps);
}

function ContentRenderer({ event }: EventRendererProps) {
  return <div data-testid="content-renderer">content:{event.type}</div>;
}

function StatusRenderer({ event }: EventRendererProps) {
  return <div data-testid="status-renderer">status:{event.type}</div>;
}

function WeirdRenderer() {
  return <div data-testid="weird-renderer" />;
}

function rendererPlugin(
  id: string,
  renderers: Array<{ eventType: string; component: React.ComponentType<EventRendererProps> }>,
): PluginManifest {
  return {
    id,
    name: id,
    version: '1.0.0',
    author: 'test',
    contributions: { eventRenderers: renderers },
    activate() {},
  } as unknown as PluginManifest;
}

async function activatePlugin(registry: PluginRegistry, plugin: PluginManifest) {
  await act(async () => {
    await registry.install(plugin);
    await registry.activate(plugin.id);
  });
}

function renderWithRegistry(
  registry: PluginRegistry | null,
  children: React.ReactNode = <div data-testid="child">kid</div>,
) {
  return render(
    <PluginRegistryContext.Provider value={registry}>
      <RegistryProvider>{children}</RegistryProvider>
    </PluginRegistryContext.Provider>,
  );
}

beforeEach(() => {
  resetEventRegistry();
});

// ---------------------------------------------------------------------------
// 1. Context API delegates to core-registry
// ---------------------------------------------------------------------------

describe('EventRendererContext API', () => {
  let ctx: ReturnType<typeof useEventRendererRegistry> | null = null;

  function Probe() {
    ctx = useEventRendererRegistry();
    return null;
  }

  beforeEach(() => {
    ctx = null;
  });

  it('registerRenderer/hasRenderer/getRenderer/getRegisteredTypes operate on the shared core-registry', async () => {
    const registry = makeRegistry();
    renderWithRegistry(registry, <Probe />);

    expect(ctx!.hasRenderer('custom_evt')).toBe(false);
    expect(ctx!.getRenderer('custom_evt')).toBeNull();

    ctx!.registerRenderer('custom_evt', ContentRenderer);

    // Visible both through the context API and the core-registry module
    expect(ctx!.hasRenderer('custom_evt')).toBe(true);
    expect(ctx!.getRenderer('custom_evt')).toBe(ContentRenderer);
    expect(hasEventRenderer('custom_evt')).toBe(true);
    expect(getEventRenderer('custom_evt')).toBe(ContentRenderer);
    expect(ctx!.getRegisteredTypes()).toContain('custom_evt');
  });

  it('renderEvent renders the registered component; unknown types render null', () => {
    const registry = makeRegistry();
    renderWithRegistry(registry, <Probe />);

    ctx!.registerRenderer('custom_evt', ContentRenderer);
    const node = ctx!.renderEvent({
      type: 'custom_evt',
    } as unknown as StreamingEvent);
    render(<>{node}</>);
    expect(screen.getByTestId('content-renderer')).toHaveTextContent(
      'content:custom_evt',
    );

    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    expect(
      ctx!.renderEvent({ type: 'nope' } as unknown as StreamingEvent),
    ).toBeNull();
    warnSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// 2. Bridging plugin renderers on mount
// ---------------------------------------------------------------------------

describe('renderer bridge on mount', () => {
  it('renders children and copies known-event-type renderers from the PluginRegistry into the core-registry', async () => {
    const registry = makeRegistry();
    await activatePlugin(
      registry,
      rendererPlugin('test.renderers', [
        { eventType: 'content', component: ContentRenderer },
        { eventType: 'status', component: StatusRenderer },
      ]),
    );

    renderWithRegistry(registry);

    expect(screen.getByTestId('child')).toHaveTextContent('kid');
    expect(getEventRenderer('content')).toBe(ContentRenderer);
    expect(getEventRenderer('status')).toBe(StatusRenderer);
    expect(hasEventRenderer('tool_call')).toBe(false);
  });

  it('does NOT bridge renderers for event types outside the known list', async () => {
    const registry = makeRegistry();
    await activatePlugin(
      registry,
      rendererPlugin('test.mixed', [
        { eventType: 'content', component: ContentRenderer },
        { eventType: 'weird_type', component: WeirdRenderer },
      ]),
    );

    renderWithRegistry(registry);

    expect(hasEventRenderer('content')).toBe(true);
    expect(hasEventRenderer('weird_type')).toBe(false);
    expect(getRegisteredEventTypes()).toEqual(['content']);
  });
});

// ---------------------------------------------------------------------------
// 3. No PluginRegistry in context
// ---------------------------------------------------------------------------

describe('without a PluginRegistry', () => {
  it('warns and initializes no renderers, but still renders children', () => {
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    renderWithRegistry(null);

    expect(screen.getByTestId('child')).toBeInTheDocument();
    expect(getRegisteredEventTypes()).toEqual([]);
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('no PluginRegistry found'),
    );
    warnSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// 4+5. Subscription to late plugin activation
// ---------------------------------------------------------------------------

describe('late plugin activation', () => {
  it('bridges renderers from plugins activated after mount (via registry subscription)', async () => {
    const registry = makeRegistry();
    renderWithRegistry(registry);

    // Nothing bridged yet
    expect(getRegisteredEventTypes()).toEqual([]);

    await activatePlugin(
      registry,
      rendererPlugin('test.late', [
        { eventType: 'status', component: StatusRenderer },
      ]),
    );

    expect(getEventRenderer('status')).toBe(StatusRenderer);
  });

  it('stops bridging after unmount (subscription cleaned up)', async () => {
    const registry = makeRegistry();
    const { unmount } = renderWithRegistry(registry);
    unmount();

    await activatePlugin(
      registry,
      rendererPlugin('test.postunmount', [
        { eventType: 'content', component: ContentRenderer },
      ]),
    );

    expect(hasEventRenderer('content')).toBe(false);
    expect(getRegisteredEventTypes()).toEqual([]);
  });
});
