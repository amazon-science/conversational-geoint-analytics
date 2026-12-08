/**
 * axe-core audit of shared UI primitives. A failure here means the primitive
 * itself ships an accessibility defect into every screen that uses it.
 */
import React from 'react';
import { render, fireEvent } from '@testing-library/react';
import { expectNoA11yViolations } from '../helpers/a11y';
import { Button } from '@/components/ui/button';
import { IconButton } from '@/components/ui/icon-button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Label } from '@/components/ui/label';
import { SearchInput } from '@/components/ui/search-input';
import { ThemeToggle } from '@/components/ui/theme-toggle';
import { Alert, AlertTitle, AlertDescription } from '@/components/ui/alert';
import { AccessibilityWidget } from '@/components/accessibility/accessibility-widget';
import { Plus } from 'lucide-react';

jest.mock('lucide-react', () => require('../helpers/lucide-aria-hidden'));
jest.mock('next-themes', () => ({
  useTheme: () => ({ setTheme: jest.fn(), resolvedTheme: 'light' }),
}));

describe('UI primitives a11y', () => {
  it('detects an icon-only button with no accessible name (harness sanity)', async () => {
    const { container } = render(
      <button>
        <Plus />
      </button>,
    );
    await expect(expectNoA11yViolations(container)).rejects.toThrow(
      /button-name/,
    );
  });

  it('Button', async () => {
    const { container } = render(<Button>Save</Button>);
    await expectNoA11yViolations(container);
  });

  it('IconButton with label', async () => {
    const { container } = render(
      <IconButton label="Add item">
        <Plus />
      </IconButton>,
    );
    await expectNoA11yViolations(container);
  });

  it('Input + Label', async () => {
    const { container } = render(
      <div>
        <Label htmlFor="n">Name</Label>
        <Input id="n" />
        <Label htmlFor="t">Notes</Label>
        <Textarea id="t" />
      </div>,
    );
    await expectNoA11yViolations(container);
  });

  it('SearchInput', async () => {
    const { container } = render(<SearchInput />);
    await expectNoA11yViolations(container);
  });

  it('ThemeToggle', async () => {
    const { container } = render(<ThemeToggle />);
    await expectNoA11yViolations(container);
  });

  it('Alert', async () => {
    const { container } = render(
      <Alert>
        <AlertTitle>Heads up</AlertTitle>
        <AlertDescription>Something happened.</AlertDescription>
      </Alert>,
    );
    await expectNoA11yViolations(container);
  });

  it('AccessibilityWidget (off and on)', async () => {
    const { container, getByRole } = render(<AccessibilityWidget />);
    await expectNoA11yViolations(container);
    fireEvent.click(getByRole('button', { name: /^enable accessibility$/i }));
    await expectNoA11yViolations(container);
  });
});
