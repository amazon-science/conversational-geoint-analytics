/**
 * CONTRACT — ArtifactEventRenderer
 *
 * Props: { event: ArtifactEvent, className? }.
 *
 * Rendering:
 *  - Always shows an "Artifact" header card.
 *  - Shows the event title when present.
 *  - Content preview = first 2 NON-EMPTY lines of event.content (blank lines
 *    are dropped before slicing).
 *  - Persisted artifact with no content → shows the
 *    "Saved to workspace — click to view" placeholder instead of a preview.
 *  - Not persisted and no content → neither placeholder nor preview.
 *
 * Click behavior:
 *  - Sets the chat UI store's activeArtifactId to event.artifact_id.
 *  - Dispatches the show_artifact UI action with
 *    { artifact_id, split_if_needed: true }.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

// Boundary mock: ui-action-handler mutates the viewport/selection zustand
// stores (app-level side effects outside this component's layer).
jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));

import { ArtifactEventRenderer } from '@/components/chat/event-renderers/artifact-event-renderer';
import { useChatUIStore } from '@/lib/store/chat-ui-slice';
import { handleUIAction } from '@/lib/store/ui-action-handler';
import type { ArtifactEvent } from '@/lib/services/streaming-types';

function createArtifactEvent(
  overrides: Partial<ArtifactEvent> = {},
): ArtifactEvent {
  return {
    type: 'artifact',
    response_id: 'resp-123',
    sequence: 1,
    timestamp: new Date().toISOString(),
    artifact_id: 'artifact-1',
    title: 'Analysis Report',
    content: 'line one\nline two\nline three',
    artifact_type: 'markdown',
    persisted: false,
    ...overrides,
  } as ArtifactEvent;
}

describe('ArtifactEventRenderer — rendering', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useChatUIStore.setState({ activeArtifactId: null });
  });

  it('renders the header and the artifact title', () => {
    render(<ArtifactEventRenderer event={createArtifactEvent()} />);

    expect(screen.getByText('Artifact')).toBeInTheDocument();
    expect(screen.getByText('Analysis Report')).toBeInTheDocument();
  });

  it('previews only the first two lines of content', () => {
    render(<ArtifactEventRenderer event={createArtifactEvent()} />);

    const preview = screen.getByText(/line one/);
    expect(preview).toHaveTextContent('line two');
    expect(preview).not.toHaveTextContent('line three');
  });

  it('skips blank lines when building the preview', () => {
    const event = createArtifactEvent({
      content: '\n\nfirst real line\n\nsecond real line\nthird',
    });

    render(<ArtifactEventRenderer event={event} />);

    const preview = screen.getByText(/first real line/);
    expect(preview).toHaveTextContent('second real line');
    expect(preview).not.toHaveTextContent('third');
  });

  it('shows the saved-to-workspace placeholder for persisted artifacts without content', () => {
    const event = createArtifactEvent({ persisted: true, content: '' });

    render(<ArtifactEventRenderer event={event} />);

    expect(
      screen.getByText('Saved to workspace — click to view'),
    ).toBeInTheDocument();
  });

  it('prefers the content preview over the placeholder when a persisted artifact has content', () => {
    const event = createArtifactEvent({
      persisted: true,
      content: 'persisted body',
    });

    render(<ArtifactEventRenderer event={event} />);

    expect(screen.getByText('persisted body')).toBeInTheDocument();
    expect(
      screen.queryByText('Saved to workspace — click to view'),
    ).not.toBeInTheDocument();
  });

  it('renders neither preview nor placeholder for an unpersisted artifact without content', () => {
    const event = createArtifactEvent({
      persisted: false,
      content: '',
      title: 'Empty One',
    });

    render(<ArtifactEventRenderer event={event} />);

    expect(screen.getByText('Empty One')).toBeInTheDocument();
    expect(
      screen.queryByText('Saved to workspace — click to view'),
    ).not.toBeInTheDocument();
    expect(document.querySelector('pre')).toBeNull();
  });

  it('omits the title paragraph when the event has no title', () => {
    const event = createArtifactEvent({ title: '', content: 'body only' });

    render(<ArtifactEventRenderer event={event} />);

    expect(screen.getByText('body only')).toBeInTheDocument();
    expect(screen.queryByText('Analysis Report')).not.toBeInTheDocument();
  });
});

describe('ArtifactEventRenderer — click behavior', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useChatUIStore.setState({ activeArtifactId: null });
  });

  it('activates the artifact in the chat UI store and dispatches show_artifact', async () => {
    const user = userEvent.setup();
    const event = createArtifactEvent({ artifact_id: 'artifact-42' });

    render(<ArtifactEventRenderer event={event} />);

    expect(useChatUIStore.getState().activeArtifactId).toBeNull();

    await user.click(screen.getByText('Artifact'));

    expect(useChatUIStore.getState().activeArtifactId).toBe('artifact-42');
    expect(handleUIAction).toHaveBeenCalledWith({
      action: 'show_artifact',
      params: { artifact_id: 'artifact-42', split_if_needed: true },
    });
  });
});
