import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

// Mock problematic ESM modules
jest.mock('react-markdown', () => {
  return function MockMarkdown({ children }: { children: any }) {
    return <div data-testid="mock-markdown">{children}</div>;
  };
});

jest.mock('react-syntax-highlighter', () => ({
  Prism: function MockPrism({ children }: { children: any }) {
    return <pre data-testid="mock-syntax-highlighter">{children}</pre>;
  },
}));

jest.mock('react-syntax-highlighter/dist/cjs/styles/prism', () => ({
  vscDarkPlus: {},
  oneLight: {},
}));

jest.mock('remark-gfm', () => ({}));
jest.mock('remark-math', () => ({}));
jest.mock('rehype-katex', () => ({}));

import { StatusEventRenderer } from '@/components/chat/event-renderers/status-event-renderer';
import { createStatusEvent } from '@/__tests__/helpers/eventHelpers';

describe('StatusEventRenderer', () => {
  it('renders the status line as text under a status header', () => {
    const event = createStatusEvent(
      'processing',
      'Waiting for training job train-42 (3/10 epochs)',
    );
    render(<StatusEventRenderer event={event} />);

    expect(screen.getByText('Status Update')).toBeInTheDocument();
    expect(
      screen.getByText('Waiting for training job train-42 (3/10 epochs)'),
    ).toBeInTheDocument();
  });

  it('shows a JSON-looking message verbatim rather than parsing it', () => {
    const message = JSON.stringify({ title: 'Planning route' });
    const event = createStatusEvent('processing', message);
    render(<StatusEventRenderer event={event} />);

    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.queryByText('Planning route')).not.toBeInTheDocument();
  });
});
