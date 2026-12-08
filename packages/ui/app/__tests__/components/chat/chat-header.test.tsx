/**
 * Contract of ChatHeader (components/chat/chat-header.tsx):
 *
 * - Renders the app title from the runtime config (RuntimeConfigProvider);
 *   falls back to "Fangorn" when the config has no appTitle.
 * - Clicking the logo/title block clears the message store state
 *   (useMessageStore.getState().clearMessages()) BEFORE navigating home via
 *   router.push('/').
 * - Desktop (viewport wider than 480px — media query does not match):
 *   - Shows a "Settings" icon button and a "User menu" dropdown trigger.
 *   - Does NOT show the mobile "Open menu" hamburger.
 *   - Opening the user menu shows the user's first + last name, email, and a
 *     Sign Out entry; an "Admin" badge appears only when the profile role is
 *     'admin'. When there is no authenticated user, no profile label is shown.
 * - Mobile (max-width: 480px matches):
 *   - Shows only the "Open menu" hamburger (no Settings / User menu buttons).
 *   - Clicking it opens a full-screen menu with the app title, a close
 *     button, a chat search input, the chat list, and a Settings footer row.
 *   - While chats are loading, shows "Loading chats...".
 *   - With no chats and no search query, shows "No chat history".
 *   - Search filters chats by case-insensitive, trimmed substring match on
 *     the title; a non-matching query shows "No matching chats found"; a
 *     whitespace-only query shows all chats.
 *   - The chat whose id matches the current route (/chat/<id>, or 'new' for
 *     '/') is marked active.
 *   - Clicking a chat item, the close button, the backdrop overlay, or the
 *     footer Settings row closes the menu.
 * - React.memo comparator: re-renders are skipped unless chat_id or title of
 *   the `chat` prop changes (the header keeps rendering correctly across
 *   prop changes either way).
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

// ---------------------------------------------------------------------------
// Boundary mocks
// ---------------------------------------------------------------------------

// next/navigation (router boundary)
const mockPush = jest.fn();
let mockPathname = '/';
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
  usePathname: () => mockPathname,
}));

// zustand message store (store boundary for component tests)
let storeState: Record<string, unknown>;
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: Object.assign(
    jest.fn(() => storeState),
    { getState: jest.fn(() => storeState) },
  ),
}));

// auth boundary (feeds useUserProfile and LogoutButton)
let mockUser: {
  id: string;
  name?: string;
  email?: string;
  groups?: string[];
  role?: string;
} | null;
const mockLogout = jest.fn();
jest.mock('@/hooks/auth', () => ({
  useAuth: () => ({
    user: mockUser,
    isLoading: false,
    isAuthenticated: !!mockUser,
    logout: mockLogout,
  }),
}));

// SDK client boundary (used by ChatItem)
jest.mock('@fangorn/react', () => ({
  useFangorn: () => ({}),
}));

// Theme boundary (used by CachedLogo)
jest.mock('next-themes', () => ({
  useTheme: () => ({ resolvedTheme: 'light' }),
}));

// The shared lucide-react mock does not export every icon this tree needs;
// extend it for this suite only.
jest.mock('lucide-react', () => {
  const actual = jest.requireActual('lucide-react');
  const ReactLib = jest.requireActual('react');
  const make = (name: string) => {
    const Icon = ReactLib.forwardRef(
      (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
        ReactLib.createElement('svg', {
          ref,
          'data-testid': `lucide-${name.toLowerCase()}`,
          ...props,
        }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return {
    ...actual,
    Settings2: make('Settings2'),
    User2: make('User2'),
    Menu: make('Menu'),
    MoreHorizontal: make('MoreHorizontal'),
    Pencil: make('Pencil'),
    LogOut: make('LogOut'),
  };
});

// Browser API boundary: matchMedia (used by useMediaQuery)
let isExtraSmallScreen = false;
beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: jest.fn().mockImplementation((query: string) => ({
      matches: isExtraSmallScreen,
      media: query,
      onchange: null,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      addListener: jest.fn(),
      removeListener: jest.fn(),
      dispatchEvent: jest.fn(),
    })),
  });
});

import { ChatHeader } from '@/components/chat/chat-header';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from '@/lib/runtime-config';
import { useMessageStore } from '@/lib/store/message/message-slice';
import type { ChatSession } from '@/lib/types';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const makeChat = (id: string, title: string): ChatSession =>
  ({
    chat_id: id,
    user_id: 'u1',
    workspace_id: 'ws1',
    title,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    status: 'active',
    messages: [],
    metadata: {},
    usage: {},
  }) as ChatSession;

function renderHeader(opts?: {
  appTitle?: string | null;
  chat?: ChatSession | null;
}) {
  const config: PublicRuntimeConfig = {
    ...DEFAULT_RUNTIME_CONFIG,
    appTitle: opts?.appTitle === undefined ? 'Test Console' : opts.appTitle,
  };
  return render(
    <RuntimeConfigProvider config={config}>
      <ChatHeader chat={opts?.chat} />
    </RuntimeConfigProvider>,
  );
}

async function openMobileMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: 'Open menu' }));
}

/** The backdrop overlay only exists while the mobile menu is open. */
const menuBackdrop = () => document.querySelector('.fixed.inset-0');

beforeEach(() => {
  jest.clearAllMocks();
  mockPathname = '/';
  isExtraSmallScreen = false;
  mockUser = {
    id: 'u1',
    name: 'Jane Doe',
    email: 'jane@example.com',
    groups: [],
    role: 'user',
  };
  storeState = {
    chats: [],
    isLoadingChats: false,
    clearMessages: jest.fn(),
    updateChatTitle: jest.fn(),
    animatingTitles: {},
    completeTitleAnimation: jest.fn(),
  };
});

// ---------------------------------------------------------------------------
// Title + navigation
// ---------------------------------------------------------------------------

describe('title and home navigation', () => {
  it('renders the configured app title', () => {
    renderHeader({ appTitle: 'GeoInt Console' });
    expect(screen.getByText('GeoInt Console')).toBeInTheDocument();
    expect(screen.queryByText('Fangorn')).not.toBeInTheDocument();
  });

  it('falls back to "Fangorn" when no app title is configured', () => {
    renderHeader({ appTitle: null });
    expect(screen.getByText('Fangorn')).toBeInTheDocument();
  });

  it('clicking the logo clears message state before navigating home', async () => {
    const user = userEvent.setup();
    renderHeader();
    await user.click(screen.getByTitle('Go to home'));

    const clearMessages = storeState.clearMessages as jest.Mock;
    expect(clearMessages).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledWith('/');
    // Contract: state is cleared BEFORE navigation.
    expect(clearMessages.mock.invocationCallOrder[0]).toBeLessThan(
      mockPush.mock.invocationCallOrder[0],
    );
  });
});

// ---------------------------------------------------------------------------
// Desktop layout
// ---------------------------------------------------------------------------

describe('desktop layout (wide viewport)', () => {
  it('shows Settings and User menu buttons but no hamburger', () => {
    renderHeader();
    expect(screen.getByRole('button', { name: 'Settings' })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'User menu' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Open menu' }),
    ).not.toBeInTheDocument();
  });

  it('user menu shows name, email and Sign Out for a regular user (no Admin badge)', async () => {
    const user = userEvent.setup();
    renderHeader();
    await user.click(screen.getByRole('button', { name: 'User menu' }));

    expect(await screen.findByText('Jane Doe')).toBeInTheDocument();
    expect(screen.getByText('jane@example.com')).toBeInTheDocument();
    expect(screen.getByText('Sign Out')).toBeInTheDocument();
    expect(screen.queryByText('Admin')).not.toBeInTheDocument();
  });

  it('user menu shows the Admin badge for admin users', async () => {
    mockUser = { ...mockUser!, role: 'admin' };
    const user = userEvent.setup();
    renderHeader();
    await user.click(screen.getByRole('button', { name: 'User menu' }));

    expect(await screen.findByText('Admin')).toBeInTheDocument();
  });

  it('user menu shows no profile label when there is no authenticated user', async () => {
    mockUser = null;
    const user = userEvent.setup();
    renderHeader();
    await user.click(screen.getByRole('button', { name: 'User menu' }));

    // The dropdown opens but contains neither a profile label nor Sign Out
    // (LogoutButton renders nothing when unauthenticated).
    expect(screen.queryByText('Jane Doe')).not.toBeInTheDocument();
    expect(screen.queryByText(/@/)).not.toBeInTheDocument();
    expect(screen.queryByText('Sign Out')).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Mobile layout
// ---------------------------------------------------------------------------

describe('mobile layout (max-width: 480px)', () => {
  beforeEach(() => {
    isExtraSmallScreen = true;
  });

  it('shows only the hamburger; no Settings/User menu icon buttons', () => {
    renderHeader();
    expect(
      screen.getByRole('button', { name: 'Open menu' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Settings' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'User menu' }),
    ).not.toBeInTheDocument();
  });

  it('opens the full-screen menu with title, search, and footer; close button dismisses it', async () => {
    const user = userEvent.setup();
    renderHeader({ appTitle: 'GeoInt Console' });

    expect(menuBackdrop()).toBeNull();
    await openMobileMenu(user);

    expect(menuBackdrop()).not.toBeNull();
    expect(
      screen.getByRole('heading', { name: 'GeoInt Console' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close menu' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Search' })).toBeInTheDocument();
    expect(screen.getByText('Settings')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Close menu' }));
    expect(menuBackdrop()).toBeNull();
  });

  it('clicking the backdrop overlay closes the menu', async () => {
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);
    const backdrop = menuBackdrop();
    expect(backdrop).not.toBeNull();

    await user.click(backdrop as HTMLElement);
    expect(menuBackdrop()).toBeNull();
  });

  it('shows the loading indicator while chats are loading', async () => {
    storeState.isLoadingChats = true;
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);

    expect(screen.getByText('Loading chats...')).toBeInTheDocument();
    expect(screen.queryByText('No chat history')).not.toBeInTheDocument();
  });

  it('shows "No chat history" when there are no chats and no search query', async () => {
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);

    expect(screen.getByText('No chat history')).toBeInTheDocument();
  });

  it('lists all chats and marks the routed chat active', async () => {
    mockPathname = '/chat/c2';
    storeState.chats = [
      makeChat('c1', 'Alpha analysis'),
      makeChat('c2', 'Beta operations'),
    ];
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);

    expect(screen.getByText('Alpha analysis')).toBeInTheDocument();
    expect(screen.getByText('Beta operations')).toBeInTheDocument();

    // The active chat is derived from the /chat/<id> route segment.
    const activeLink = screen
      .getByText('Beta operations')
      .closest('a') as HTMLAnchorElement;
    const inactiveLink = screen
      .getByText('Alpha analysis')
      .closest('a') as HTMLAnchorElement;
    expect(activeLink.className).toContain('bg-sidebar-active');
    expect(inactiveLink.className).not.toContain('bg-sidebar-active');
  });

  it('marks no chat active on an unrelated route, and the "new" chat active at "/"', async () => {
    storeState.chats = [makeChat('new', 'New chat'), makeChat('c1', 'Alpha')];
    const user = userEvent.setup();

    // Unrelated route: neither '/' nor '/chat/...'
    mockPathname = '/settings';
    const first = renderHeader();
    await openMobileMenu(user);
    for (const title of ['New chat', 'Alpha']) {
      const link = screen.getByText(title).closest('a') as HTMLAnchorElement;
      expect(link.className).not.toContain('bg-sidebar-active');
    }
    first.unmount();

    // Home route: the pseudo chat id 'new' is active.
    mockPathname = '/';
    renderHeader();
    await openMobileMenu(user);
    const newLink = screen.getByText('New chat').closest('a') as HTMLAnchorElement;
    const otherLink = screen.getByText('Alpha').closest('a') as HTMLAnchorElement;
    expect(newLink.className).toContain('bg-sidebar-active');
    expect(otherLink.className).not.toContain('bg-sidebar-active');
  });

  it('clicking a chat item closes the menu', async () => {
    storeState.chats = [makeChat('c1', 'Alpha analysis')];
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);
    expect(menuBackdrop()).not.toBeNull();

    await user.click(screen.getByText('Alpha analysis'));
    expect(menuBackdrop()).toBeNull();
  });

  it('filters chats case-insensitively with trimming; whitespace-only shows all', async () => {
    storeState.chats = [
      makeChat('c1', 'Alpha analysis'),
      makeChat('c2', 'Beta operations'),
    ];
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);

    // Expand the search input, then type a padded uppercase query.
    await user.click(screen.getByRole('button', { name: 'Search' }));
    const input = screen.getByPlaceholderText('Search chats...');
    await user.type(input, '  ALPHA  ');

    expect(screen.getByText('Alpha analysis')).toBeInTheDocument();
    expect(screen.queryByText('Beta operations')).not.toBeInTheDocument();

    // Whitespace-only query shows all chats again.
    await user.clear(input);
    await user.type(input, '   ');
    expect(screen.getByText('Alpha analysis')).toBeInTheDocument();
    expect(screen.getByText('Beta operations')).toBeInTheDocument();
  });

  it('shows "No matching chats found" for a query with no hits', async () => {
    storeState.chats = [makeChat('c1', 'Alpha analysis')];
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);

    await user.click(screen.getByRole('button', { name: 'Search' }));
    await user.type(screen.getByPlaceholderText('Search chats...'), 'zzz');

    expect(screen.getByText('No matching chats found')).toBeInTheDocument();
    expect(screen.queryByText('No chat history')).not.toBeInTheDocument();
    expect(screen.queryByText('Alpha analysis')).not.toBeInTheDocument();
  });

  it('the footer Settings row closes the menu', async () => {
    const user = userEvent.setup();
    renderHeader();
    await openMobileMenu(user);
    expect(menuBackdrop()).not.toBeNull();

    await user.click(screen.getByText('Settings'));
    expect(menuBackdrop()).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Memoization contract
// ---------------------------------------------------------------------------

describe('React.memo comparator', () => {
  // The comparator's only observable effect is whether the inner component
  // renders again. ChatHeader is the sole caller of useMessageStore() while
  // the mobile menu is closed, and that hook is a jest.fn, so its call count
  // is a direct render counter. The provider config object is kept
  // referentially stable across rerenders so the memo comparator — not a
  // context-value change — decides whether a re-render happens.
  const stableConfig: PublicRuntimeConfig = {
    ...DEFAULT_RUNTIME_CONFIG,
    appTitle: 'Test Console',
  };
  const ui = (chat: ChatSession | null | undefined) => (
    <RuntimeConfigProvider config={stableConfig}>
      <ChatHeader chat={chat} />
    </RuntimeConfigProvider>
  );
  const renderCount = () =>
    (useMessageStore as unknown as jest.Mock).mock.calls.length;

  it('skips re-render for identical chat identity, re-renders on any change', () => {
    const { rerender } = render(ui(null));
    expect(screen.getByText('Test Console')).toBeInTheDocument();

    // null -> null: comparator treats both-missing as equal -> no re-render.
    let before = renderCount();
    rerender(ui(null));
    expect(renderCount()).toBe(before);

    // null -> chat: one side missing -> re-render.
    before = renderCount();
    rerender(ui(makeChat('c1', 'Alpha')));
    expect(renderCount()).toBeGreaterThan(before);

    // Same chat_id + title (new object identity): memoized -> no re-render.
    before = renderCount();
    rerender(ui(makeChat('c1', 'Alpha')));
    expect(renderCount()).toBe(before);

    // Title changed: re-render.
    before = renderCount();
    rerender(ui(makeChat('c1', 'Renamed')));
    expect(renderCount()).toBeGreaterThan(before);

    // chat_id changed (same title): re-render.
    before = renderCount();
    rerender(ui(makeChat('c2', 'Renamed')));
    expect(renderCount()).toBeGreaterThan(before);

    // chat -> null: other side missing -> re-render.
    before = renderCount();
    rerender(ui(null));
    expect(renderCount()).toBeGreaterThan(before);
  });

  it('memoization never suppresses store-driven state (header still interactive after equal-prop rerender)', async () => {
    const user = userEvent.setup();
    const { rerender } = render(ui(makeChat('c1', 'Alpha')));
    rerender(ui(makeChat('c1', 'Alpha')));

    await user.click(screen.getByTitle('Go to home'));
    expect(mockPush).toHaveBeenCalledWith('/');
    expect(
      (storeState.clearMessages as jest.Mock),
    ).toHaveBeenCalledTimes(1);
  });
});
