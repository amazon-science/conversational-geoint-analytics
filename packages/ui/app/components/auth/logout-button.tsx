'use client';

import { useState, forwardRef } from 'react';
import { useAuth } from '@/hooks/auth';
import { Button } from '@/components/ui/button';
import { LogOut, Loader2, AlertTriangle } from 'lucide-react';
import { isServerSide } from '@/hooks/auth/utils';

interface LogoutButtonProps {
  className?: string;
  label?: string;
  variant?:
    | 'default'
    | 'destructive'
    | 'outline'
    | 'secondary'
    | 'ghost'
    | 'link';
  size?: 'default' | 'sm' | 'lg' | 'icon';
  onClick?: (event: React.MouseEvent<HTMLButtonElement>) => void;
  // Allow any other props that might come from parent components like DropdownMenuItem
  [key: string]: any;
}

export const LogoutButton = forwardRef<HTMLButtonElement, LogoutButtonProps>(
  (
    {
      className,
      label = 'Sign Out',
      variant = 'ghost',
      size = 'sm',
      onClick,
      ...props
    },
    ref,
  ) => {
    const { isAuthenticated, logout } = useAuth();
    const [isLoggingOut, setIsLoggingOut] = useState(false);
    const [error, setError] = useState<string | null>(null);

    if (isServerSide()) {
      return null;
    }

    if (!isAuthenticated) {
      return null;
    }

    const handleSignOut = async (e: React.MouseEvent<HTMLButtonElement>) => {
      try {
        setIsLoggingOut(true);
        setError(null);

        if (onClick) {
          onClick(e);
        }

        await logout();
        // No setIsLoggingOut(false) on success: logout redirects/refreshes.
      } catch (err) {
        console.error('Logout error:', err);
        setError('Sign out failed');
        setIsLoggingOut(false);
      }
    };

    if (isLoggingOut) {
      return (
        <Button
          variant={variant}
          size={size}
          disabled
          className={className}
          ref={ref}
          {...props}
        >
          <Loader2 className="mr-2 icon-sm icon-spin" />
          Signing out...
        </Button>
      );
    }

    if (error) {
      return (
        <Button
          variant="destructive"
          size={size}
          onClick={handleSignOut}
          className={className}
          title={error}
          ref={ref}
          {...props}
        >
          <AlertTriangle className="mr-2 icon-sm" />
          Retry sign out
        </Button>
      );
    }

    return (
      <Button
        variant={variant}
        size={size}
        onClick={handleSignOut}
        className={className}
        ref={ref}
        {...props}
      >
        <LogOut className="mr-2 icon-sm" />
        {label}
      </Button>
    );
  },
);

LogoutButton.displayName = 'LogoutButton';
