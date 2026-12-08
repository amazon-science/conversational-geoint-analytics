'use client';

import React from 'react';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn } from '@/lib/utils';

const iconButtonVariants = cva(
  'inline-flex items-center justify-center transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 cursor-pointer',
  {
    variants: {
      variant: {
        default:
          'hover:bg-surface-accent active:bg-surface-tertiary focus-visible:ring-primary',
        primary:
          'bg-primary text-primary-foreground hover:bg-accent-hover active:bg-primary/95 focus-visible:ring-primary',
        secondary:
          'bg-secondary text-secondary-foreground hover:bg-secondary/80 active:bg-secondary/90 focus-visible:ring-secondary',
        ghost:
          'hover:bg-surface-accent active:bg-surface-tertiary focus-visible:ring-primary',
        outline:
          'border border-border-medium hover:bg-surface-accent active:bg-surface-tertiary focus-visible:ring-primary',
        destructive:
          'hover:bg-destructive/10 hover:text-destructive-text active:bg-destructive/20 focus-visible:ring-destructive',
        subtle:
          'hover:bg-surface-accent active:bg-surface-secondary focus-visible:ring-primary/50',
        // Special variant for custom styling (like the chat submit button)
        custom: '',
      },
      size: {
        xs: 'h-6 w-6 rounded',
        sm: 'h-8 w-8 rounded-md',
        md: 'h-10 w-10 rounded-md',
        lg: 'h-12 w-12 rounded-lg',
        xl: 'h-14 w-14 rounded-lg',
      },
      shape: {
        square: '',
        circle: 'rounded-full',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'md',
      shape: 'square',
    },
  },
);

export interface IconButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof iconButtonVariants> {
  label?: string; // For accessibility
  isLoading?: boolean;
  loadingIcon?: React.ReactNode;
}

const IconButton = React.forwardRef<HTMLButtonElement, IconButtonProps>(
  (
    {
      className,
      variant,
      size,
      shape,
      children,
      label,
      isLoading = false,
      loadingIcon,
      disabled,
      ...props
    },
    ref,
  ) => {
    return (
      <button
        ref={ref}
        className={cn(iconButtonVariants({ variant, size, shape }), className)}
        disabled={disabled || isLoading}
        aria-label={label}
        {...props}
      >
        {isLoading && loadingIcon ? loadingIcon : children}
        {label && <span className="sr-only">{label}</span>}
      </button>
    );
  },
);

IconButton.displayName = 'IconButton';

export { IconButton, iconButtonVariants };
