/**
 * Contract for components/ui/search-input.tsx — SearchInput
 *
 * - Renders a button labeled "Search" (aria-label) that toggles an inline
 *   search text input between collapsed and expanded states.
 * - Collapsed (initial): the input is disabled and visually hidden.
 * - Clicking the Search button expands the input (enabled) and focuses it
 *   shortly afterwards (100ms timeout).
 * - Typing into the input updates its value and invokes onSearch with the
 *   current query on every change.
 * - Blurring the input collapses it ONLY when the query is empty/whitespace;
 *   a non-empty query keeps it expanded.
 * - Pressing Escape clears the query, collapses the input, and blurs it.
 * - placeholder prop customizes the input placeholder (default "Search...").
 * - Clicking the Search button while expanded collapses the input again.
 */

import { render, screen, fireEvent, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SearchInput } from '@/components/ui/search-input';

describe('SearchInput', () => {
  it('renders a search toggle button and a disabled input initially', () => {
    render(<SearchInput />);

    expect(screen.getByRole('button', { name: 'Search' })).toBeInTheDocument();
    const input = screen.getByPlaceholderText('Search...');
    expect(input).toBeDisabled();
  });

  it('uses a custom placeholder when provided', () => {
    render(<SearchInput placeholder="Find datasets" />);

    expect(screen.getByPlaceholderText('Find datasets')).toBeInTheDocument();
  });

  it('expands and enables the input when the search button is clicked', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));

    expect(screen.getByPlaceholderText('Search...')).toBeEnabled();
  });

  it('focuses the input shortly after expanding', () => {
    jest.useFakeTimers();
    try {
      render(<SearchInput />);
      fireEvent.click(screen.getByRole('button', { name: 'Search' }));

      act(() => {
        jest.advanceTimersByTime(150);
      });

      expect(screen.getByPlaceholderText('Search...')).toHaveFocus();
    } finally {
      jest.useRealTimers();
    }
  });

  it('collapses again when the button is clicked while expanded', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);
    const button = screen.getByRole('button', { name: 'Search' });

    await user.click(button);
    expect(screen.getByPlaceholderText('Search...')).toBeEnabled();

    await user.click(button);
    expect(screen.getByPlaceholderText('Search...')).toBeDisabled();
  });

  it('calls onSearch with the query on every keystroke and shows typed value', async () => {
    const user = userEvent.setup();
    const onSearch = jest.fn();
    render(<SearchInput onSearch={onSearch} />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, 'abc');

    expect(input).toHaveValue('abc');
    expect(onSearch.mock.calls.map((c) => c[0])).toEqual(['a', 'ab', 'abc']);
  });

  it('typing works without an onSearch callback', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, 'hello');

    expect(input).toHaveValue('hello');
  });

  it('collapses on blur when the query is empty', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    expect(input).toBeEnabled();

    fireEvent.blur(input);

    expect(input).toBeDisabled();
  });

  it('collapses on blur when the query is only whitespace', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, '   ');

    fireEvent.blur(input);

    expect(input).toBeDisabled();
  });

  it('stays expanded on blur when the query is non-empty', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, 'query');

    fireEvent.blur(input);

    expect(input).toBeEnabled();
    expect(input).toHaveValue('query');
  });

  it('Escape clears the query and collapses the input', async () => {
    const user = userEvent.setup();
    const onSearch = jest.fn();
    render(<SearchInput onSearch={onSearch} />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, 'boats');
    expect(input).toHaveValue('boats');

    fireEvent.keyDown(input, { key: 'Escape' });

    expect(input).toHaveValue('');
    expect(input).toBeDisabled();
  });

  it('other keys do not collapse or clear the input', async () => {
    const user = userEvent.setup();
    render(<SearchInput />);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search...');
    await user.type(input, 'x');

    fireEvent.keyDown(input, { key: 'Enter' });

    expect(input).toHaveValue('x');
    expect(input).toBeEnabled();
  });
});
