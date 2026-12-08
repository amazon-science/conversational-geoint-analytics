/**
 * CONTRACT — UIActionEventRenderer
 *
 * Given a `ui_action` streaming event ({ action: string, params: object }),
 * the renderer displays a card containing:
 *  - a fixed "UI Action" header
 *  - the action name
 *  - a formatted params preview:
 *      * no params / empty params  -> action only, no arrow separator
 *      * 1..3 entries              -> compact inline "{ k: <json v>, ... }"
 *      * more than 3 entries       -> pretty-printed JSON.stringify(params)
 *      * unserializable params     -> String(params) fallback (never throws)
 *  - the params preview, when present, is joined to the action with a
 *    "→" (U+2192) separator.
 *  - a caller-provided className is applied to the root element.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { UIActionEventRenderer } from '@/components/chat/event-renderers/ui-action-event-renderer';
import type { UIActionEvent } from '@/lib/services/streaming-types';

function makeEvent(
  action: string,
  params: Record<string, unknown>,
): UIActionEvent {
  return {
    type: 'ui_action',
    response_id: 'resp-1',
    sequence: 1,
    timestamp: new Date().toISOString(),
    action,
    params,
  } as UIActionEvent;
}

describe('UIActionEventRenderer', () => {
  it('renders the header and the action name', () => {
    render(<UIActionEventRenderer event={makeEvent('open_map', {})} />);

    expect(screen.getByText('UI Action')).toBeInTheDocument();
    expect(screen.getByText('open_map')).toBeInTheDocument();
  });

  it('omits the arrow and params preview when params is empty', () => {
    const { container } = render(
      <UIActionEventRenderer event={makeEvent('zoom_to', {})} />,
    );

    expect(container.textContent).not.toContain('→');
    expect(container.textContent).not.toContain('{');
  });

  it('omits the params preview when params is missing entirely', () => {
    const event = makeEvent('reset_view', undefined as never);
    const { container } = render(<UIActionEventRenderer event={event} />);

    expect(screen.getByText('reset_view')).toBeInTheDocument();
    expect(container.textContent).not.toContain('→');
  });

  it('renders up to 3 params inline as compact key: value pairs', () => {
    const event = makeEvent('pan_to', { lon: -122.4, lat: 37.8, zoom: 10 });
    const { container } = render(<UIActionEventRenderer event={event} />);

    expect(container.textContent).toContain('→');
    expect(
      screen.getByText('{ lon: -122.4, lat: 37.8, zoom: 10 }'),
    ).toBeInTheDocument();
  });

  it('JSON-stringifies string values inline (quotes preserved)', () => {
    const event = makeEvent('select_layer', { layer: 'vessels' });
    render(<UIActionEventRenderer event={event} />);

    expect(screen.getByText('{ layer: "vessels" }')).toBeInTheDocument();
  });

  it('pretty-prints params as JSON when there are more than 3 entries', () => {
    const params = { a: 1, b: 2, c: 3, d: 4 };
    const event = makeEvent('configure', params);
    const { container } = render(<UIActionEventRenderer event={event} />);

    // Multi-line JSON.stringify output, not the compact inline form
    expect(container.textContent).toContain(JSON.stringify(params, null, 2));
    expect(container.textContent).not.toContain('a: 1,');
  });

  it('falls back to String(params) when params cannot be serialized', () => {
    const circular: Record<string, unknown> = { a: 1, b: 2, c: 3, d: 4 };
    circular.self = circular; // JSON.stringify throws on circular refs
    const event = makeEvent('boom', circular);

    const { container } = render(<UIActionEventRenderer event={event} />);

    expect(container.textContent).toContain('boom');
    expect(container.textContent).toContain('[object Object]');
    expect(container.textContent).not.toContain('"a"'); // not JSON output
  });

  it('applies a caller-provided className to the root element', () => {
    const { container } = render(
      <UIActionEventRenderer
        event={makeEvent('open_map', {})}
        className="custom-marker-class"
      />,
    );

    expect(container.firstElementChild).toHaveClass('custom-marker-class');
  });
});
