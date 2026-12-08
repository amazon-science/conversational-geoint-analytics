'use client';

import React from 'react';
import { Slot } from '@radix-ui/react-slot';
import { cva, type VariantProps } from 'class-variance-authority';

import { cn } from '@/lib/utils';

const buttonVariants = cva(
  'inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium ring-offset-background transition-all focus-visible:outline-hidden focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 cursor-pointer',
  {
    variants: {
      variant: {
        default:
          'bg-button-default text-button-default-foreground hover:bg-button-default-hover active:bg-button-default-hover focus-visible:ring-button-default shadow-sm',
        destructive:
          'bg-destructive text-destructive-foreground hover:bg-destructive/90 active:bg-destructive/95 focus-visible:ring-destructive shadow-sm',
        outline:
          'border border-border-medium bg-background hover:bg-surface-accent hover:border-border-strong focus-visible:ring-primary',
        secondary:
          'bg-secondary text-secondary-foreground hover:bg-secondary/80 active:bg-secondary/90 focus-visible:ring-secondary shadow-sm',
        ghost:
          'hover:bg-surface-accent hover:text-accent-foreground focus-visible:ring-primary',
        link: 'text-primary-text underline-offset-4 hover:underline focus-visible:ring-primary',
        success:
          'bg-success text-success-foreground hover:bg-success/90 active:bg-success/95 focus-visible:ring-success shadow-sm',
        warning:
          'bg-warning text-warning-foreground hover:bg-warning/90 active:bg-warning/95 focus-visible:ring-warning shadow-sm',
        minimal:
          'text-content-secondary hover:text-content-primary hover:bg-surface-secondary/50 focus-visible:ring-primary/50',
        subtle:
          'bg-primary text-primary-foreground hover:bg-accent-hover active:bg-primary/95 focus-visible:ring-primary shadow-sm',
      },
      size: {
        xs: 'h-7 px-2 text-xs',
        sm: 'h-9 px-3 text-sm',
        default: 'h-10 px-4 text-sm',
        lg: 'h-11 px-6 text-base',
        xl: 'h-12 px-8 text-base',
        icon: 'h-10 w-10 p-0',
        'icon-sm': 'h-9 w-9 p-0',
        'icon-xs': 'h-7 w-7 p-0',
      },
      animation: {
        none: '',
        subtle: 'active:scale-95',
        bounce: 'hover:scale-105 active:scale-95',
        pulse: 'animate-pulse',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'default',
      animation: 'subtle',
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, animation, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : 'button';
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, animation, className }))}
        ref={ref}
        {...props}
      />
    );
  },
);
Button.displayName = 'Button';

export { Button, buttonVariants };
