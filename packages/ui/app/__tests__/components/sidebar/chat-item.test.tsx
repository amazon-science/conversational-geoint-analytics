/**
 * ChatItem contract (components/sidebar/chat-item.tsx)
 *
 * A single sidebar row for a chat session, rendered as a link:
 *
 *  - Renders the chat title inside a link pointing to `/chat/<chat_id>`;
 *    the special chat_id "new" links to `/` instead.
 *  - Clicking the row invokes the onClick prop.
 *  - A "Chat options" button opens a dropdown with "Rename" and "Delete":
 *      - Delete invokes the onDelete prop WITHOUT triggering the row's
 *        onClick navigation handler (event is stopped).
 *      - Rename swaps the title for an inline text input pre-filled with
 *        the current title, plus Save / Cancel buttons.
 *  - Rename editing behavior:
 *      - Save with a changed, non-empty title calls the store's
 *        updateChatTitle(client, chat_id, newTitle) and exits edit mode.
 *      - Save with an unchanged title does NOT call updateChatTitle and
 *        exits edit mode showing the original title.
 *      - Save with a whitespace-only title does NOT call updateChatTitle
 *        and restores the original title.
 *      - Cancel discards edits, restores the original title, and never
 *        calls updateChatTitle.
 *      - Enter in the input saves; Escape cancels.
 *  - Title animation: when the store's animatingTitles map has an entry
 *    for this chat, that title takes display precedence over chat.title
 *    (typewriter animation deletes the old title then types the new one);
 *    when the animation completes, completeTitleAnimation(chat_id) is
 *    invoked exactly for the animating chat. A plain title change with no
 *    animatingTitles entry never calls completeTitleAnimation.
 *  - Memoization: the component re-renders when isActive, chat_id or
 *    chat.title change (e.g. a changed title must actually appear).
 *
 * Boundaries mocked: @fangorn/react client and the zustand message store
 * (component test). Dropdown menu, Input, Button, AnimatedTitle and the
 * typewriter hook are real.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import type { ChatSession } from '@/lib/types';

// --- Boundary mocks ---------------------------------------------------------

const mockClient = { workspace: 'ws-1' };
jest.mock('@fangorn/react', () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock (wired via moduleNameMapper) exports a
// fixed icon list; fill in any icons ChatItem needs that it doesn't cover yet
// (notably MoreHorizontal) without altering the shared mock.
jest.mock('lucide-react', () => {
  const shared = jest.requireActual('lucide-react');
  const ReactActual = jest.requireActual('react');
  const stubIcon = (name: string) => {
    const Icon = ReactActual.forwardRef(
      (props: Record<string, unknown>, ref: unknown) =>
        ReactActual.createElement('svg', {
          ref,
          'data-testid': `lucide-${name.toLowerCase()}`,
          'aria-label': name,
          ...props,
        }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  const ensure = (name: string) => shared[name] ?? stubIcon(name);
  return {
    ...shared,
    Trash2: ensure('Trash2'),
    MoreHorizontal: ensure('MoreHorizontal'),
    Pencil: ensure('Pencil'),
    Check: ensure('Check'),
    X: ensure('X'),
  };
});

type StoreState = {
  updateChatTitle: jest.Mock;
  completeTitleAnimation: jest.Mock;
  animatingTitles: Record<string, string>;
};

let storeState: StoreState;

jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: (selector?: (s: StoreState) => unknown) =>
    selector ? selector(storeState) : storeState,
}));

import { ChatItem } from '@/components/sidebar/chat-item';

// --- Fixtures ----------------------------------------------------------------

function makeChat(overrides: Partial<ChatSession> = {}): ChatSession {
  return {
    chat_id: 'chat-1',
    user_id: 'user-1',
    workspace_id: 'ws-1',
    title: 'Maritime patterns',
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    status: 'active',
    messages: [],
    metadata: {},
    usage: {},
    ...overrides,
  } as ChatSession;
}

beforeEach(() => {
  storeState = {
    updateChatTitle: jest.fn().mockResolvedValue(undefined),
    completeTitleAnimation: jest.fn(),
    animatingTitles: {},
  };
});

// ---------------------------------------------------------------------------
// Rendering & navigation
// ---------------------------------------------------------------------------

describe('ChatItem — rendering and navigation', () => {
  it('renders the chat title inside a link to /chat/<chat_id>', () => {
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', '/chat/chat-1');
    expect(link).toHaveTextContent('Maritime patterns');
  });

  it("links to '/' when chat_id is 'new'", () => {
    render(
      <ChatItem
        chat={makeChat({ chat_id: 'new', title: 'New chat' })}
        isActive={false}
      />,
    );
    expect(screen.getByRole('link')).toHaveAttribute('href', '/');
  });

  it('invokes onClick when the row is clicked', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    render(<ChatItem chat={makeChat()} isActive={false} onClick={onClick} />);

    await user.click(screen.getByText('Maritime patterns'));
    expect(onClick).toHaveBeenCalledTimes(1);
    // Still in display mode — no rename input appeared.
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Options dropdown
// ---------------------------------------------------------------------------

describe('ChatItem — options dropdown', () => {
  it('opens a menu with Rename and Delete options', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    await user.click(screen.getByRole('button', { name: 'Chat options' }));

    expect(await screen.findByText('Rename')).toBeInTheDocument();
    expect(screen.getByText('Delete')).toBeInTheDocument();
  });

  it('Delete invokes onDelete without triggering row navigation onClick', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    const onDelete = jest.fn();
    render(
      <ChatItem
        chat={makeChat()}
        isActive={false}
        onClick={onClick}
        onDelete={onDelete}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Chat options' }));
    await user.click(await screen.findByText('Delete'));

    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('does not crash when Delete is clicked without an onDelete handler', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    await user.click(screen.getByRole('button', { name: 'Chat options' }));
    await user.click(await screen.findByText('Delete'));

    // Row is still rendered normally afterwards.
    expect(screen.getByText('Maritime patterns')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Rename flow
// ---------------------------------------------------------------------------

async function enterRenameMode(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: 'Chat options' }));
  await user.click(await screen.findByText('Rename'));
  // handleRename preventDefault()s the click, which keeps the (modal) Radix
  // menu open; dismiss it so the rename editor underneath is accessible.
  if (screen.queryByRole('menu')) {
    await user.keyboard('{Escape}');
  }
  return await screen.findByRole('textbox');
}

describe('ChatItem — rename flow', () => {
  it('gives the rename input an accessible name', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    await enterRenameMode(user);

    expect(
      screen.getByRole('textbox', { name: 'Chat title' }),
    ).toBeInTheDocument();
  });

  it('Rename swaps the title for an input pre-filled with the current title', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    expect(input).toHaveValue('Maritime patterns');
    expect(
      screen.getByRole('button', { name: /save/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /cancel/i }),
    ).toBeInTheDocument();
    // The static title span is replaced by the editor.
    expect(screen.queryByText('Maritime patterns')).not.toBeInTheDocument();
  });

  it('saving a changed title calls updateChatTitle(client, chat_id, newTitle) and exits edit mode', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, 'Renamed chat');
    await user.click(screen.getByRole('button', { name: /save/i }));

    expect(storeState.updateChatTitle).toHaveBeenCalledWith(
      mockClient,
      'chat-1',
      'Renamed chat',
    );
    await waitFor(() =>
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
    );
  });

  it('saving an unchanged title does not call updateChatTitle', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    await enterRenameMode(user);
    await user.click(screen.getByRole('button', { name: /save/i }));

    expect(storeState.updateChatTitle).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
    );
    expect(screen.getByText('Maritime patterns')).toBeInTheDocument();
  });

  it('saving a whitespace-only title does not call updateChatTitle and restores the original', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, '   ');
    await user.click(screen.getByRole('button', { name: /save/i }));

    expect(storeState.updateChatTitle).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.getByText('Maritime patterns')).toBeInTheDocument(),
    );
  });

  it('Cancel discards edits and restores the original title', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, 'Discarded edit');
    await user.click(screen.getByRole('button', { name: /cancel/i }));

    expect(storeState.updateChatTitle).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByText('Maritime patterns')).toBeInTheDocument();
  });

  it('re-opening rename after a cancel starts from the current title again', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    let input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, 'Half-typed');
    await user.click(screen.getByRole('button', { name: /cancel/i }));

    input = await enterRenameMode(user);
    expect(input).toHaveValue('Maritime patterns');
  });

  it('Enter in the input saves the new title', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, 'Enter-saved{Enter}');

    expect(storeState.updateChatTitle).toHaveBeenCalledWith(
      mockClient,
      'chat-1',
      'Enter-saved',
    );
    await waitFor(() =>
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
    );
  });

  it('Escape in the input cancels without saving', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.clear(input);
    await user.type(input, 'Escape-discarded{Escape}');

    expect(storeState.updateChatTitle).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByText('Maritime patterns')).toBeInTheDocument();
  });

  it('other keys in the input neither save nor cancel', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const input = await enterRenameMode(user);
    await user.type(input, '{Tab}');

    expect(storeState.updateChatTitle).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Options button visibility (hover / active affordance)
// ---------------------------------------------------------------------------

describe('ChatItem — options button visibility', () => {
  it('is hidden (opacity-0) for an inactive, unhovered row and visible on hover', async () => {
    const user = userEvent.setup();
    render(<ChatItem chat={makeChat()} isActive={false} />);

    const button = screen.getByRole('button', { name: 'Chat options' });
    expect(button.className).toContain('opacity-0');

    await user.hover(screen.getByRole('link'));
    expect(button.className).toContain('opacity-100');

    await user.unhover(screen.getByRole('link'));
    expect(button.className).toContain('opacity-0');
  });

  it('is always visible for the active row', () => {
    render(<ChatItem chat={makeChat()} isActive={true} />);
    expect(
      screen.getByRole('button', { name: 'Chat options' }).className,
    ).toContain('opacity-100');
  });
});

// ---------------------------------------------------------------------------
// Title animation (animatingTitles precedence + completion callback)
// ---------------------------------------------------------------------------

describe('ChatItem — animating titles', () => {
  afterEach(() => {
    jest.useRealTimers();
  });

  it('animates to the animatingTitles entry and reports completion for this chat', async () => {
    jest.useFakeTimers();
    const chat = makeChat({ title: 'Old' });
    const { rerender } = render(<ChatItem chat={chat} isActive={false} />);
    expect(screen.getByText('Old')).toBeInTheDocument();

    // Server produced a generated title; store now animates it in. Flip
    // isActive so the memoized component re-renders and reads new store state.
    storeState.animatingTitles = { 'chat-1': 'Generated title' };
    rerender(<ChatItem chat={chat} isActive={true} />);

    // Run the typewriter to completion (delete 'Old', pause, type new title).
    act(() => {
      jest.advanceTimersByTime(10_000);
    });

    expect(screen.getByText('Generated title')).toBeInTheDocument();
    expect(storeState.completeTitleAnimation).toHaveBeenCalledWith('chat-1');
  });

  it('a plain chat.title change animates in but never calls completeTitleAnimation', async () => {
    jest.useFakeTimers();
    const { rerender } = render(
      <ChatItem chat={makeChat({ title: 'Before' })} isActive={false} />,
    );

    rerender(
      <ChatItem chat={makeChat({ title: 'After' })} isActive={false} />,
    );

    act(() => {
      jest.advanceTimersByTime(10_000);
    });

    expect(screen.getByText('After')).toBeInTheDocument();
    expect(storeState.completeTitleAnimation).not.toHaveBeenCalled();
  });

  it('an animatingTitles entry for a DIFFERENT chat does not override this title', () => {
    storeState.animatingTitles = { 'other-chat': 'Somebody else' };
    render(<ChatItem chat={makeChat()} isActive={false} />);

    expect(screen.getByText('Maritime patterns')).toBeInTheDocument();
    expect(screen.queryByText('Somebody else')).not.toBeInTheDocument();
  });
});
