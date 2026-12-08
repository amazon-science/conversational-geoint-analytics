import React from 'react';

import { cn } from '@/lib/utils';

export type TextareaProps = React.TextareaHTMLAttributes<HTMLTextAreaElement>;

// Cache for computed class names to prevent recalculations on each render
const classNameCache = new Map<string, string>();

const Textarea = React.memo(
  React.forwardRef<HTMLTextAreaElement, TextareaProps>(
    ({ className, onKeyDown, onChange, ...props }, ref) => {
      const computedClassName = React.useMemo(() => {
        const cacheKey = className || '';
        if (classNameCache.has(cacheKey)) {
          return classNameCache.get(cacheKey)!;
        }

        const result = cn(
          'flex min-h-[80px] w-full rounded-md border border-control bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-hidden focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50',
          className,
        );
        classNameCache.set(cacheKey, result);
        return result;
      }, [className]);

      // Simple pass-through key handler with no processing
      const handleKeyDown = React.useCallback(
        (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
          if (onKeyDown) {
            onKeyDown(e);
          }
        },
        [onKeyDown],
      );

      // Make sure change events are always passed directly without any modification
      const handleChange = React.useCallback(
        (e: React.ChangeEvent<HTMLTextAreaElement>) => {
          if (onChange) {
            onChange(e);
          }
        },
        [onChange],
      );

      return (
        <textarea
          className={computedClassName}
          ref={ref}
          onKeyDown={handleKeyDown}
          onChange={handleChange}
          {...props}
        />
      );
    },
  ),
  (prevProps, nextProps) => {
    // Only re-render if these key properties change
    // This helps prevent unnecessary re-renders during rapid typing
    return (
      prevProps.value === nextProps.value &&
      prevProps.disabled === nextProps.disabled &&
      prevProps.className === nextProps.className &&
      prevProps.onKeyDown === nextProps.onKeyDown &&
      prevProps.onChange === nextProps.onChange &&
      prevProps.placeholder === nextProps.placeholder
    );
  },
);

Textarea.displayName = 'Textarea';

export { Textarea };
