/**
 * Renderer registry coverage — pins the unified tool-rendering model.
 *
 * Tool events (tool_call / tool_return) deliberately have NO per-event
 * renderers: the event stream pairs them (synthesizing an activity for an
 * orphaned return) into `tool_activity` before anything renders. The legacy
 * split-card renderers (ToolCallEventRenderer / ToolReturnEventRenderer)
 * were deleted; these tests fail if either the plugin or the core registry
 * quietly resurrects that second render path.
 *
 * Coverage is derived from the StreamingEventType taxonomy minus the
 * exclusions below, so a newly added event type with no renderer — and no
 * documented reason to lack one — fails here instead of warning at runtime.
 */

import React from 'react';
import { render } from '@testing-library/react';
import '@testing-library/jest-dom';
import { StreamingEventType } from '@fangorn/core';
import {
  getEventRenderer,
  hasEventRenderer,
  getRegisteredEventTypes,
  resetEventRegistry,
  initializeEventRenderers,
} from '@/lib/store/core-registry';
import { coreRenderersPlugin } from '@/lib/plugins/core-renderers-plugin';
import { createContentEvent } from '@/__tests__/helpers/eventHelpers';

/** Event types with no standalone renderer, each with why it needs none. */
const NO_STANDALONE_RENDERER: Record<string, string> = {
  tool_call: 'paired into tool_activity before anything renders',
  tool_return: 'paired into tool_activity before anything renders',
  worker_start: 'consumed by the source partition as a worker group bracket',
  worker_end: 'consumed by the source partition as a worker group bracket',
  note: 'recorded on the server-side research board; no UI surface yet',
  user_message: 'the user turn renders from the message store, not the stream',
  scheduled_execution_started: 'writes scheduled-tasks viewport state only',
  scheduled_execution_progress: 'writes scheduled-tasks viewport state only',
  scheduled_execution_completed: 'writes scheduled-tasks viewport state only',
};

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));

const pluginRendererTypes = () =>
  (coreRenderersPlugin.contributions?.eventRenderers ?? []).map(
    (c: { eventType: string }) => c.eventType,
  );

describe('Core renderers plugin — unified tool rendering', () => {
  it('registers tool_activity as the ONLY tool renderer', () => {
    const types = pluginRendererTypes();
    expect(types).toContain('tool_activity');
    // The legacy per-event tool renderers must stay dead — re-registering
    // them re-splits every tool call into disjoint call/return cards.
    expect(types).not.toContain('tool_call');
    expect(types).not.toContain('tool_return');
  });

  it('covers every event type the stream renders standalone', () => {
    const types = pluginRendererTypes();
    const required = Object.values(StreamingEventType).filter(
      (type) => !(type in NO_STANDALONE_RENDERER),
    );

    expect(required.length).toBeGreaterThan(0);
    for (const type of required) {
      expect(types).toContain(type);
    }
  });

  it('excludes only event types that still exist in the taxonomy', () => {
    // A renamed or deleted type must not linger in the exclusion set, or it
    // silently exempts nothing while its replacement goes unchecked.
    const taxonomy = Object.values(StreamingEventType) as string[];
    for (const excluded of Object.keys(NO_STANDALONE_RENDERER)) {
      expect(taxonomy).toContain(excluded);
    }
  });

  it('every contribution provides a component', () => {
    for (const c of coreRenderersPlugin.contributions?.eventRenderers ?? []) {
      expect(typeof c.component).toBe('function');
    }
  });
});

describe('Core registry behavior', () => {
  beforeEach(() => {
    resetEventRegistry();
  });

  it('registers and retrieves renderers by type', () => {
    const Mock = ({ event }: any) => (
      <div data-testid="mock-renderer">{event.content}</div>
    );
    initializeEventRenderers({ content: Mock });

    expect(hasEventRenderer('content')).toBe(true);
    expect(getRegisteredEventTypes()).toContain('content');

    const Renderer = getEventRenderer('content')!;
    const { getByTestId } = render(
      <Renderer event={createContentEvent('hello')} />,
    );
    expect(getByTestId('mock-renderer')).toHaveTextContent('hello');
  });

  it('returns null for unregistered event types', () => {
    expect(getEventRenderer('non_existent_type')).toBeNull();
    expect(hasEventRenderer('non_existent_type')).toBe(false);
  });
});
