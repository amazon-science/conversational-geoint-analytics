/**
 * Contract for components/ui/dropdown-menu.tsx — shadcn-style wrappers around
 * @radix-ui/react-dropdown-menu.
 *
 * - DropdownMenu/Trigger/Content compose into an accessible menu: the
 *   trigger is a button with aria-haspopup="menu"; content is hidden until
 *   opened; clicking the trigger opens a menu (role="menu") in a portal.
 * - DropdownMenuItem renders role="menuitem"; selecting it fires onSelect
 *   and closes the menu; disabled items are exposed as disabled.
 * - DropdownMenuCheckboxItem renders role="menuitemcheckbox" reflecting
 *   `checked` via aria-checked, shows the check indicator only when
 *   checked, and reports toggles through onCheckedChange.
 * - DropdownMenuRadioGroup/RadioItem render role="menuitemradio"; the item
 *   matching the group value is aria-checked and shows the circle
 *   indicator; selecting another fires onValueChange with its value.
 * - DropdownMenuLabel renders its text; inset adds left padding (pl-8) on
 *   Label, Item and SubTrigger.
 * - DropdownMenuSeparator renders a separator inside the menu.
 * - DropdownMenuShortcut renders a <span> with its children and merges
 *   className.
 * - DropdownMenuSub/SubTrigger/SubContent: the sub trigger shows a
 *   chevron-right glyph and opens a nested menu.
 * - DropdownMenuContent: themeStyle="startup" switches rounded-lg styling
 *   (vs default rounded-md); custom className merges; sideOffset defaults.
 * - All wrappers merge className and forward refs.
 */

import { createRef } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Reuse the shared lucide-react mock but add the Circle icon, which the
// shared mock does not export (the radio item's indicator glyph).
jest.mock('lucide-react', () => {
  const shared = jest.requireActual('lucide-react');
  const React = jest.requireActual('react');
  const Circle = React.forwardRef(
    (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
      React.createElement('svg', {
        ref,
        'data-testid': 'lucide-circle',
        ...props,
      }),
  );
  Circle.displayName = 'LucideCircle';
  return { ...shared, Circle };
});

import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuCheckboxItem,
  DropdownMenuRadioItem,
  DropdownMenuRadioGroup,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuGroup,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
  DropdownMenuSubContent,
} from '@/components/ui/dropdown-menu';

// Radix disables pointer events on the body while a menu is open, which
// trips userEvent's visibility check inside portals in jsdom.
const setupUser = () =>
  userEvent.setup({ pointerEventsCheck: 0 });

describe('DropdownMenu composition', () => {
  it('hides content until the trigger is clicked, then shows a menu', async () => {
    const user = setupUser();
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>Open menu</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem>First action</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const trigger = screen.getByRole('button', { name: 'Open menu' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    await user.click(trigger);

    expect(await screen.findByRole('menu')).toBeInTheDocument();
    expect(
      screen.getByRole('menuitem', { name: 'First action' }),
    ).toBeInTheDocument();
  });

  it('selecting an item fires onSelect and closes the menu', async () => {
    const user = setupUser();
    const onSelect = jest.fn();
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem onSelect={onSelect}>Do thing</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    await user.click(
      await screen.findByRole('menuitem', { name: 'Do thing' }),
    );

    expect(onSelect).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.queryByRole('menu')).not.toBeInTheDocument(),
    );
  });

  it('disabled items are exposed as disabled and are not selectable', async () => {
    const user = setupUser();
    const onSelect = jest.fn();
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem disabled onSelect={onSelect}>
            Locked
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const item = await screen.findByRole('menuitem', { name: 'Locked' });
    expect(item).toHaveAttribute('data-disabled');
    await user.click(item);
    expect(onSelect).not.toHaveBeenCalled();
    expect(screen.getByRole('menu')).toBeInTheDocument();
  });
});

describe('DropdownMenuContent styling', () => {
  it('uses rounded-md by default and merges custom className', async () => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent className="custom-content">
          <DropdownMenuItem>A</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const menu = await screen.findByRole('menu');
    expect(menu.className).toContain('rounded-md');
    expect(menu.className).not.toContain('rounded-lg');
    expect(menu).toHaveClass('custom-content');
  });

  it('switches to rounded-lg styling for the startup theme', async () => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent themeStyle="startup">
          <DropdownMenuItem>A</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const menu = await screen.findByRole('menu');
    expect(menu.className).toContain('rounded-lg');
    expect(menu.className).not.toContain('rounded-md');
  });
});

describe('DropdownMenuCheckboxItem', () => {
  const renderCheckbox = (checked: boolean, onCheckedChange = jest.fn()) => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuCheckboxItem
            checked={checked}
            onCheckedChange={onCheckedChange}
          >
            Show grid
          </DropdownMenuCheckboxItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );
    return onCheckedChange;
  };

  it('reflects checked state via aria-checked and shows the indicator', async () => {
    renderCheckbox(true);

    // note: the mocked Check icon contributes "Check" to the accessible
    // name when the indicator is visible, so match on a substring.
    const item = await screen.findByRole('menuitemcheckbox', {
      name: /Show grid/,
    });
    expect(item).toHaveAttribute('aria-checked', 'true');
    expect(item.querySelector('[data-testid="lucide-check"]')).not.toBeNull();
  });

  it('hides the indicator when unchecked and reports toggles', async () => {
    const user = setupUser();
    const onCheckedChange = renderCheckbox(false);

    const item = await screen.findByRole('menuitemcheckbox', {
      name: 'Show grid',
    });
    expect(item).toHaveAttribute('aria-checked', 'false');
    expect(item.querySelector('[data-testid="lucide-check"]')).toBeNull();

    await user.click(item);
    expect(onCheckedChange).toHaveBeenCalledWith(true);
  });
});

describe('DropdownMenuRadioGroup / RadioItem', () => {
  it('marks the item matching the group value and reports selection changes', async () => {
    const user = setupUser();
    const onValueChange = jest.fn();
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuRadioGroup value="chat" onValueChange={onValueChange}>
            <DropdownMenuRadioItem value="chat">Chat</DropdownMenuRadioItem>
            <DropdownMenuRadioItem value="cedar">Cedar</DropdownMenuRadioItem>
          </DropdownMenuRadioGroup>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const chat = await screen.findByRole('menuitemradio', { name: 'Chat' });
    const cedar = screen.getByRole('menuitemradio', { name: 'Cedar' });

    expect(chat).toHaveAttribute('aria-checked', 'true');
    expect(cedar).toHaveAttribute('aria-checked', 'false');
    expect(chat.querySelector('[data-testid="lucide-circle"]')).not.toBeNull();
    expect(cedar.querySelector('[data-testid="lucide-circle"]')).toBeNull();

    await user.click(cedar);
    expect(onValueChange).toHaveBeenCalledWith('cedar');
  });
});

describe('DropdownMenuLabel / Separator / Shortcut / inset', () => {
  it('renders label text, separator, and shortcut inside the menu', async () => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuLabel>Section</DropdownMenuLabel>
          <DropdownMenuSeparator data-testid="sep" />
          <DropdownMenuGroup>
            <DropdownMenuItem>
              Copy
              <DropdownMenuShortcut className="short-extra">
                ⌘C
              </DropdownMenuShortcut>
            </DropdownMenuItem>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    expect(await screen.findByText('Section')).toBeInTheDocument();
    expect(screen.getByTestId('sep')).toBeInTheDocument();
    const shortcut = screen.getByText('⌘C');
    expect(shortcut.tagName).toBe('SPAN');
    expect(shortcut).toHaveClass('short-extra');
    expect(shortcut.className).toContain('ml-auto');
  });

  it('inset adds pl-8 padding to Label and Item; absent otherwise', async () => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuLabel inset>Inset label</DropdownMenuLabel>
          <DropdownMenuItem inset>Inset item</DropdownMenuItem>
          <DropdownMenuItem>Plain item</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    expect((await screen.findByText('Inset label')).className).toContain(
      'pl-8',
    );
    expect(
      screen.getByRole('menuitem', { name: 'Inset item' }).className,
    ).toContain('pl-8');
    expect(
      screen.getByRole('menuitem', { name: 'Plain item' }).className,
    ).not.toContain('pl-8');
  });
});

describe('DropdownMenuSub', () => {
  it('sub trigger shows a chevron and opens a nested menu on click', async () => {
    const user = setupUser();
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuSub>
            <DropdownMenuSubTrigger inset className="sub-extra">
              More tools
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent className="subcontent-extra">
              <DropdownMenuItem>Nested action</DropdownMenuItem>
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const subTrigger = await screen.findByText('More tools');
    expect(
      subTrigger.querySelector('[data-testid="lucide-chevronright"]'),
    ).not.toBeNull();
    expect(subTrigger.className).toContain('pl-8');
    expect(subTrigger).toHaveClass('sub-extra');
    expect(
      screen.queryByRole('menuitem', { name: 'Nested action' }),
    ).not.toBeInTheDocument();

    await user.click(subTrigger);

    const nested = await screen.findByRole('menuitem', {
      name: 'Nested action',
    });
    expect(nested).toBeInTheDocument();
    expect(nested.closest('.subcontent-extra')).not.toBeNull();
  });
});

describe('refs and className merging on item wrappers', () => {
  it('forwards refs and merges className on DropdownMenuItem', async () => {
    const ref = createRef<HTMLDivElement>();
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem ref={ref} className="item-extra">
            Reffed
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    const item = await screen.findByRole('menuitem', { name: 'Reffed' });
    expect(ref.current).toBe(item);
    expect(item).toHaveClass('item-extra');
    expect(item.className).toContain('cursor-default');
  });
});
