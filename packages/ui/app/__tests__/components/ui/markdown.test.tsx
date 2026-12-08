/**
 * Contract for components/ui/markdown.tsx (exports: Markdown):
 *
 * <Markdown content isStreaming?> renders `content` through ReactMarkdown
 * with gfm/math/katex plugins and a custom renderer map. The
 * observable contract:
 *
 * 1. Memoization (arePropsEqual): a re-render with identical content +
 *    isStreaming is skipped entirely. Any content change — streaming or
 *    not, prefix-growth or full replacement — produces a fresh render with
 *    the new content (semantic breaks like '.', '\n', '```', paragraph
 *    breaks and 20-char growth chunks are explicitly re-rendered during
 *    streaming).
 * 2. code renderer:
 *    - inline code (single line) renders a plain <code> element with the
 *      inline treatment, no code-block chrome (no header, no Copy button);
 *    - inline code containing newlines gets the block/pre treatment while
 *      still being a <code> element;
 *    - a non-inline node WITHOUT a language class and WITHOUT newlines is
 *      treated as a misclassified inline reference → plain <code>;
 *    - a genuine code block (language-x class, or multiline) renders the
 *      CodeBlock: header showing the language name ('text' when
 *      unspecified), a Copy button, and the highlighted code text;
 *    - array children are joined; non-string children are stringified.
 * 3. CodeBlock copy button: clicking writes the code text to
 *    navigator.clipboard, flips the label to "Copied!" for 2 seconds, then
 *    reverts to "Copy". A clipboard failure logs an error and keeps the
 *    label as "Copy".
 * 4. Element renderers: p → div (mb spacing), ul/ol/li keep list semantics,
 *    h1/h2/h3 keep heading semantics with their text, blockquote/table/
 *    thead/tbody/tr/th/td keep table semantics, and links render with
 *    target="_blank" + rel="noopener noreferrer" preserving href.
 */

import React, { ReactNode } from 'react';
import { render, screen, fireEvent, act, within } from '@testing-library/react';

// The shared lucide-react mock doesn't include the two icons this component
// uses; extend its export map (do not re-mock the module).

const lucide = require('lucide-react');
for (const name of ['CheckCircle2', 'Clipboard']) {
  if (!lucide[name]) {
    lucide[name] = (props: Record<string, unknown>) =>
      React.createElement('svg', {
        'data-testid': `lucide-${name.toLowerCase()}`,
        ...props,
      });
  }
}

// Override the global passthrough mock with one that captures props so the
// custom `components` renderers (the module's real logic) can be exercised.
jest.mock('react-markdown', () => {
  const ReactLib = require('react');
  const calls: any[] = [];
  const MockReactMarkdown = (props: any) => {
    calls.push(props);
    return ReactLib.createElement(
      'div',
      { 'data-testid': 'react-markdown' },
      props.children,
    );
  };
  MockReactMarkdown.calls = calls;
  return { __esModule: true, default: MockReactMarkdown };
});

// next-themes is a provider boundary; supply a controllable theme.
let mockTheme = 'light';
jest.mock('next-themes', () => ({
  useTheme: () => ({ theme: mockTheme }),
}));

import { Markdown } from '@/components/ui/markdown';


const MockReactMarkdown = require('react-markdown').default as {
  calls: Array<{ children: string; components: Record<string, any> }>;
};

const lastCall = () =>
  MockReactMarkdown.calls[MockReactMarkdown.calls.length - 1];

/** Render <Markdown> once and return the captured components map. */
const getComponents = () => {
  render(<Markdown content="seed" />);
  return lastCall().components;
};

/** Render one captured renderer as a component with the given props. */
const renderComponent = (
  Component: any,
  props: Record<string, unknown> & { children?: ReactNode },
) => render(React.createElement(Component, props));

beforeEach(() => {
  MockReactMarkdown.calls.length = 0;
  mockTheme = 'light';
});

describe('Markdown memoization (arePropsEqual)', () => {
  it('passes content through to the markdown renderer', () => {
    render(<Markdown content="hello world" />);
    expect(screen.getByTestId('react-markdown')).toHaveTextContent(
      'hello world',
    );
  });

  it('skips re-render when content and isStreaming are unchanged', () => {
    const { rerender } = render(<Markdown content="same" isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content="same" isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before);
  });

  it('re-renders non-streaming content changes', () => {
    const { rerender } = render(<Markdown content="one" />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content="two" />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(screen.getByTestId('react-markdown')).toHaveTextContent('two');
  });

  it('re-renders during streaming when content grows by a 20-char chunk', () => {
    const base = 'a';
    const { rerender } = render(<Markdown content={base} isStreaming />);
    const before = MockReactMarkdown.calls.length;
    const grown = base + 'x'.repeat(20); // +20 chars, no semantic break char
    rerender(<Markdown content={grown} isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(lastCall().children).toBe(grown);
  });

  it('re-renders during streaming on sentence-ending punctuation', () => {
    const { rerender } = render(<Markdown content="hello" isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content="hello there." isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(lastCall().children).toBe('hello there.');
  });

  it('re-renders during streaming on a paragraph break', () => {
    const { rerender } = render(<Markdown content="para" isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content={'para one\n\n'} isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
  });

  it('re-renders during streaming on a code-fence boundary', () => {
    const { rerender } = render(<Markdown content="see " isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content={'see ```'} isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(lastCall().children).toBe('see ```');
  });

  it('re-renders during streaming even for small non-break growth', () => {
    const { rerender } = render(<Markdown content="ab" isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content="abcd" isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(lastCall().children).toBe('abcd');
  });

  it('re-renders during streaming when content is replaced (not a prefix)', () => {
    const { rerender } = render(<Markdown content="hello" isStreaming />);
    const before = MockReactMarkdown.calls.length;
    rerender(<Markdown content="wxyz" isStreaming />);
    expect(MockReactMarkdown.calls.length).toBe(before + 1);
    expect(lastCall().children).toBe('wxyz');
  });
});

describe('code renderer', () => {
  it('renders single-line inline code as a plain <code> without block chrome', () => {
    const components = getComponents();
    const { container } = renderComponent(components.code, {
      inline: true,
      children: 'const x = 1;',
    });
    const code = container.querySelector('code');
    expect(code).toHaveTextContent('const x = 1;');
    // Inline treatment: no code-block header or copy affordance
    expect(screen.queryByRole('button', { name: /copy code/i })).toBeNull();
    expect(code!.className).not.toContain('whitespace-pre');
  });

  it('gives inline code containing newlines the block/pre treatment', () => {
    const components = getComponents();
    const { container } = renderComponent(components.code, {
      inline: true,
      children: 'line1\nline2',
    });
    const code = container.querySelector('code');
    expect(code).toBeInTheDocument();
    expect(code!.className).toContain('whitespace-pre');
    expect(screen.queryByRole('button', { name: /copy code/i })).toBeNull();
  });

  it('treats a short non-inline node with no language as an inline reference', () => {
    const components = getComponents();
    const { container } = renderComponent(components.code, {
      inline: false,
      children: 'workspace_id',
    });
    expect(container.querySelector('code')).toHaveTextContent('workspace_id');
    expect(screen.queryByRole('button', { name: /copy code/i })).toBeNull();
    expect(screen.queryByTestId('syntax-highlighter')).toBeNull();
  });

  it('renders a language-tagged block as a CodeBlock with header and highlighter', () => {
    const components = getComponents();
    renderComponent(components.code, {
      inline: false,
      className: 'language-python',
      children: 'print("hi")',
    });
    expect(screen.getByText('python')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /copy code/i })).toBeInTheDocument();
    expect(screen.getByTestId('syntax-highlighter')).toHaveTextContent(
      'print("hi")',
    );
  });

  it('defaults the language label to "text" for multiline blocks without a language', () => {
    const components = getComponents();
    renderComponent(components.code, {
      inline: false,
      children: 'line1\nline2\n',
    });
    expect(screen.getByText('text')).toBeInTheDocument();
    expect(screen.getByTestId('syntax-highlighter')).toBeInTheDocument();
  });

  it('joins array children into the highlighted code text', () => {
    const components = getComponents();
    renderComponent(components.code, {
      inline: false,
      className: 'language-js',
      children: ['const a = 1;\n', 'const b = 2;\n'],
    });
    const pre = screen.getByTestId('syntax-highlighter');
    expect(pre.textContent).toContain('const a = 1;');
    expect(pre.textContent).toContain('const b = 2;');
  });

  it('renders in dark theme without a copy affordance regression', () => {
    mockTheme = 'dark';
    const components = getComponents();
    renderComponent(components.code, {
      inline: false,
      className: 'language-sql',
      children: 'SELECT 1;\n',
    });
    expect(screen.getByText('sql')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /copy code/i })).toBeInTheDocument();
  });
});

describe('CodeBlock copy button', () => {
  let writeText: jest.Mock;

  beforeEach(() => {
    writeText = jest.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  const renderBlock = (code = 'copy me\nplease') => {
    const components = getComponents();
    renderComponent(components.code, {
      inline: false,
      className: 'language-bash',
      children: code,
    });
  };

  it('copies the code text and shows "Copied!" for two seconds', async () => {
    renderBlock('echo hi\n');
    expect(screen.getByText('Copy')).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /copy code/i }));
    });

    expect(writeText).toHaveBeenCalledWith('echo hi\n');
    expect(screen.getByText('Copied!')).toBeInTheDocument();
    expect(screen.queryByText('Copy')).toBeNull();

    await act(async () => {
      jest.advanceTimersByTime(2000);
    });
    expect(screen.getByText('Copy')).toBeInTheDocument();
    expect(screen.queryByText('Copied!')).toBeNull();
  });

  it('keeps the label as "Copy" and logs when the clipboard write fails', async () => {
    writeText.mockRejectedValue(new Error('denied'));
    const errorSpy = jest
      .spyOn(console, 'error')
      .mockImplementation(() => undefined);
    renderBlock();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /copy code/i }));
    });

    expect(screen.getByText('Copy')).toBeInTheDocument();
    expect(screen.queryByText('Copied!')).toBeNull();
    expect(errorSpy).toHaveBeenCalledWith(
      'Failed to copy code',
      expect.any(Error),
    );
    errorSpy.mockRestore();
  });
});

describe('element renderers', () => {
  it('renders paragraphs as spaced divs (no <p> nesting hazards)', () => {
    const components = getComponents();
    const { container } = renderComponent(components.p, {
      children: 'a paragraph',
    });
    expect(container.querySelector('p')).toBeNull();
    expect(screen.getByText('a paragraph').tagName).toBe('DIV');
  });

  it('renders unordered and ordered lists with list items', () => {
    const components = getComponents();
    renderComponent(components.ul, {
      children: React.createElement(components.li, { key: '1' }, 'bullet'),
    });
    const ul = screen.getByRole('list');
    expect(within(ul).getByRole('listitem')).toHaveTextContent('bullet');

    const { container } = renderComponent(components.ol, {
      children: React.createElement(components.li, { key: '1' }, 'first'),
    });
    const ol = container.querySelector('ol');
    expect(ol).toBeInTheDocument();
    expect(within(ol as HTMLElement).getByRole('listitem')).toHaveTextContent(
      'first',
    );
  });

  it('renders h1/h2/h3 as real headings with their text', () => {
    const components = getComponents();
    renderComponent(components.h1, { children: 'Title' });
    renderComponent(components.h2, { children: 'Section' });
    renderComponent(components.h3, { children: 'Subsection' });
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Title',
    );
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(
      'Section',
    );
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent(
      'Subsection',
    );
  });

  it('renders blockquotes preserving the quoted content', () => {
    const components = getComponents();
    const { container } = renderComponent(components.blockquote, {
      children: 'quoted wisdom',
    });
    const bq = container.querySelector('blockquote');
    expect(bq).toHaveTextContent('quoted wisdom');
  });

  it('renders a complete table with semantic rows and cells', () => {
    const components = getComponents();
    const table = React.createElement(
      components.table,
      {},
      React.createElement(
        components.thead,
        { key: 'h' },
        React.createElement(
          components.tr,
          {},
          React.createElement(components.th, {}, 'Name'),
        ),
      ),
      React.createElement(
        components.tbody,
        { key: 'b' },
        React.createElement(
          components.tr,
          {},
          React.createElement(components.td, {}, 'Fangorn'),
        ),
      ),
    );
    render(table);
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(
      screen.getByRole('columnheader', { name: 'Name' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Fangorn' })).toBeInTheDocument();
  });

  it('renders links opening in a new tab with noopener', () => {
    const components = getComponents();
    renderComponent(components.a, {
      href: 'https://example.com/doc',
      children: 'the doc',
    });
    const link = screen.getByRole('link', { name: 'the doc' });
    expect(link).toHaveAttribute('href', 'https://example.com/doc');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
