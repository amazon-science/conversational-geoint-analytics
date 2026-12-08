'use client';

import React from 'react';
import { cn } from '@/lib/utils';

export const MemoButton = React.memo(
  function MemoButton({
    className,
    variant = 'default',
    size = 'default',
    children,
    ...props
  }: React.ButtonHTMLAttributes<HTMLButtonElement> & {
    variant?:
      | 'default'
      | 'destructive'
      | 'outline'
      | 'secondary'
      | 'ghost'
      | 'link';
    size?: 'default' | 'sm' | 'lg' | 'icon';
  }) {
    const buttonClassName = React.useMemo(() => {
      const variantClasses = {
        default: 'bg-primary text-primary-foreground hover:bg-accent-hover',
        destructive:
          'bg-destructive text-destructive-foreground hover:bg-destructive/90',
        outline:
          'border border-subtle bg-background hover:bg-accent hover:text-accent-foreground',
        secondary:
          'bg-secondary text-secondary-foreground hover:bg-secondary/80',
        ghost: 'hover:bg-accent hover:text-accent-foreground',
        link: 'text-primary-text underline-offset-4 hover:underline',
      };

      const sizeClasses = {
        default: 'h-10 px-4 py-2',
        sm: 'h-9 rounded-md px-3',
        lg: 'h-11 rounded-md px-8',
        icon: 'h-10 w-10',
      };

      return cn(
        'inline-flex items-center justify-center rounded-md text-sm font-medium ring-offset-background transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50',
        variantClasses[variant],
        sizeClasses[size],
        className,
      );
    }, [variant, size, className]);

    return (
      <button className={buttonClassName} {...props}>
        {children}
      </button>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.children === nextProps.children &&
      prevProps.className === nextProps.className &&
      prevProps.variant === nextProps.variant &&
      prevProps.size === nextProps.size &&
      prevProps.disabled === nextProps.disabled &&
      prevProps.onClick === nextProps.onClick
    );
  },
);

export const MemoText = React.memo(
  function MemoText({
    className,
    children,
    ...props
  }: React.HTMLAttributes<HTMLSpanElement>) {
    return (
      <span className={className} {...props}>
        {children}
      </span>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.children === nextProps.children &&
      prevProps.className === nextProps.className
    );
  },
);

export const MemoContainer = React.memo(
  function MemoContainer({
    className,
    children,
    ...props
  }: React.HTMLAttributes<HTMLDivElement>) {
    return (
      <div className={className} {...props}>
        {children}
      </div>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.className === nextProps.className &&
      prevProps.children === nextProps.children
    );
  },
);

export const MemoHeader = React.memo(
  function MemoHeader({
    level = 3,
    className,
    children,
    ...props
  }: React.HTMLAttributes<HTMLHeadingElement> & {
    level?: 1 | 2 | 3 | 4 | 5 | 6;
  }) {
    return React.createElement(`h${level}`, { className, ...props }, children);
  },
  (prevProps, nextProps) => {
    return (
      prevProps.level === nextProps.level &&
      prevProps.className === nextProps.className &&
      prevProps.children === nextProps.children
    );
  },
);

export const MemoLabel = React.memo(
  function MemoLabel({
    className,
    children,
    htmlFor,
    ...props
  }: React.LabelHTMLAttributes<HTMLLabelElement>) {
    const labelClassName = React.useMemo(() => {
      return cn(
        'text-sm font-medium leading-none peer-disabled:cursor-not-allowed peer-disabled:opacity-70',
        className,
      );
    }, [className]);

    return (
      <label className={labelClassName} htmlFor={htmlFor} {...props}>
        {children}
      </label>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.className === nextProps.className &&
      prevProps.children === nextProps.children &&
      prevProps.htmlFor === nextProps.htmlFor
    );
  },
);
